"""TDD: Fase P3.A hierarchical reentrant persistence in ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.services.file_fingerprint import compute_file_sha256
from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    COMMIT_QUARANTINED,
    ManifestHeader,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
    build_run_id,
    compute_source_digest,
    plan_resume,
)
from src.domain.services.visual_enrichment_policy import (
    VISUAL_TRANSFORM_VERSION,
    VLM_ENRICHMENT_POLICY_VERSION,
)
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.ingestion_manifest import (
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)

from .test_ingest_manual_p0 import PerFileExtractor, Repo, _chunk, _images
from .test_ingest_manual_p2 import Emb, ScriptedVLM, _field, _summaries

TABLE = "| a | b |\n| --- | --- |\n| 1 | 2 |"


class PersistentRepo(Repo):
    """Repository double that remembers indexed content by file hash."""

    def exists_by_file_hash(self, file_hash: str) -> bool:
        return bool(self.upserted)


class FlakyRepo(Repo):
    """Repository double failing a deterministic upsert call."""

    def __init__(self, fail_at: int | None = None) -> None:
        super().__init__()
        self.fail_at = fail_at
        self.calls = 0

    def upsert(self, chunks, vectors) -> None:
        self.calls += 1
        if self.fail_at is not None and self.calls == self.fail_at:
            raise RuntimeError("synthetic persistence failure")
        super().upsert(chunks, vectors)


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    base = dict(
        _env_file=None,
        data_files_path=str(tmp_path),
        processed_files_path="processed",
        tenant_id="tenant-a",
        ingest_max_workers=2,
        ingest_vlm_enrichment_enabled=True,
        ingest_adaptive_cooldown_enabled=False,
        visual_enrichment_cache_enabled=False,
        ingestion_batch_size_extended=10,
        ingestion_sub_batch_size=2,
    )
    base.update(overrides)
    return Settings(**base)


def _run_id(files: list[Path], tenant: str = "tenant-a") -> str:
    hashes = [compute_file_sha256(str(path)) for path in files]
    return build_run_id(
        tenant,
        hashes,
        policy_version=VLM_ENRICHMENT_POLICY_VERSION,
        transform_version=str(VISUAL_TRANSFORM_VERSION),
    )


def _use_case(
    settings: Settings,
    extractor: PerFileExtractor,
    repository: Repo,
    vlm: ScriptedVLM | None,
) -> IngestManualUseCase:
    store = FileManifestStore(settings)
    return IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=Emb(),
        settings=settings,
        llm_engine=vlm,
        manifest_store=store,
        checkpoint_registry=FileCheckpointRegistry(store),
        integrity_verifier=ManifestIntegrityVerifier(),
    )


def _files(tmp_path: Path, count: int) -> list[Path]:
    files = [tmp_path / f"{name}.pdf" for name in ("a", "b", "c")[:count]]
    for file in files:
        file.write_bytes(file.name.encode())
    return files


def test_failed_sub_batch_is_bounded_and_resumed_without_reenriching(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 6)
    source = _files(tmp_path, 1)[0]
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(6)]
    settings = _settings(tmp_path)

    first_repo = FlakyRepo(fail_at=2)
    first_vlm = ScriptedVLM((TABLE,) * 6)
    with caplog.at_level(logging.INFO):
        _use_case(settings, PerFileExtractor({"a.pdf": chunks}), first_repo, first_vlm).execute(
            IngestionRequestDTO(file_paths=(source,))
        )

    first_summary = _summaries(caplog)[-1]
    assert first_vlm.calls == 6
    assert len(first_repo.upserted) == 4
    assert _field(first_summary, "sub_batches_committed") == "2"
    assert _field(first_summary, "sub_batches_failed") == "1"
    assert _field(first_summary, "windows_partial") == "1"
    assert _field(first_summary, "accounting") == "square"

    # Simulated process cut: new use case, same durable manifest, no memory.
    second_repo = Repo()
    second_vlm = ScriptedVLM((TABLE,) * 6)
    with caplog.at_level(logging.INFO):
        _use_case(settings, PerFileExtractor({"a.pdf": chunks}), second_repo, second_vlm).execute(
            IngestionRequestDTO(file_paths=(source,))
        )

    second_summary = _summaries(caplog)[-1]
    assert second_vlm.calls == 2  # only the failed sub-batch is re-enriched
    assert len(second_repo.upserted) == 2
    assert _field(second_summary, "windows_committed") == "1"
    assert _field(second_summary, "accounting") == "square"

    store = FileManifestStore(settings)
    manifest = store.load("tenant-a", _run_id([source]))
    assert manifest is not None
    assert len(plan_resume(manifest).committed_chunk_ids) == 6
    assert manifest.terminal_state == "completed"


def test_quarantined_window_is_isolated_and_reprocessed_in_a_new_attempt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    files = _files(tmp_path, 2)
    chunks_a = [_chunk("a.pdf", 0, images[0])]
    chunks_b = [_chunk("b.pdf", 0, images[1])]
    settings = _settings(tmp_path, ingestion_batch_size_extended=1)
    store = FileManifestStore(settings)
    run_id = _run_id(files)
    store.save_header(
        ManifestHeader(
            tenant_id="tenant-a",
            run_id=run_id,
            source_digest=compute_source_digest([compute_file_sha256(str(path)) for path in files]),
            policy_version=VLM_ENRICHMENT_POLICY_VERSION,
            transform_version=str(VISUAL_TRANSFORM_VERSION),
        )
    )
    store.append_record(
        SubBatchRecord.create(
            identity=SubBatchIdentity("tenant-a", run_id, 0, 0, 0),
            chunk_ids=(str(chunks_a[0].chunk_id),),
            persisted=0,
            maturity=VisualMaturityLedger(degraded=1),
            state=COMMIT_QUARANTINED,
        )
    )
    store.append_record(
        SubBatchRecord.create(
            identity=SubBatchIdentity("tenant-a", run_id, 1, 0, 0),
            chunk_ids=(str(chunks_b[0].chunk_id),),
            persisted=1,
            maturity=VisualMaturityLedger(enriched=1),
            state=COMMIT_COMMITTED,
        )
    )

    vlm = ScriptedVLM((TABLE, TABLE))
    repo = Repo()
    with caplog.at_level(logging.INFO):
        _use_case(
            settings,
            PerFileExtractor({"a.pdf": chunks_a, "b.pdf": chunks_b}),
            repo,
            vlm,
        ).execute(IngestionRequestDTO(file_paths=tuple(files)))

    assert vlm.calls == 1  # window 0 quarantined -> reprocessed; window 1 reused
    assert len(repo.upserted) == 1
    reloaded = store.load("tenant-a", run_id)
    assert reloaded is not None
    attempts = {
        record.identity.window_index: record.identity.attempt
        for record in reloaded.latest_records()
    }
    assert attempts[0] == 1
    assert attempts[1] == 0
    assert _field(_summaries(caplog)[-1], "accounting") == "square"


def test_tenants_never_reuse_manifests_or_committed_units(tmp_path: Path) -> None:
    images = _images(tmp_path, 2)
    source = _files(tmp_path, 1)[0]
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]

    tenant_a = _settings(tmp_path, tenant_id="tenant-a")
    vlm_a = ScriptedVLM((TABLE, TABLE))
    _use_case(tenant_a, PerFileExtractor({"a.pdf": chunks}), Repo(), vlm_a).execute(
        IngestionRequestDTO(file_paths=(source,))
    )

    tenant_b = _settings(tmp_path, tenant_id="tenant-b")
    vlm_b = ScriptedVLM((TABLE, TABLE))
    _use_case(tenant_b, PerFileExtractor({"a.pdf": chunks}), Repo(), vlm_b).execute(
        IngestionRequestDTO(file_paths=(source,))
    )

    assert vlm_a.calls == 2
    assert vlm_b.calls == 2
    store = FileManifestStore(tenant_a)
    run_id = _run_id([source])
    assert store.load("tenant-a", run_id) is not None
    assert store.load("tenant-b", run_id) is None


def test_completed_run_is_idempotent_on_reingestion(tmp_path: Path, caplog) -> None:
    images = _images(tmp_path, 2)
    source = _files(tmp_path, 1)[0]
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    settings = _settings(tmp_path)
    repo = PersistentRepo()
    first_vlm = ScriptedVLM((TABLE, TABLE))
    _use_case(settings, PerFileExtractor({"a.pdf": chunks}), repo, first_vlm).execute(
        IngestionRequestDTO(file_paths=(source,))
    )

    second_vlm = ScriptedVLM((TABLE, TABLE))
    with caplog.at_level(logging.INFO):
        result = _use_case(settings, PerFileExtractor({"a.pdf": chunks}), repo, second_vlm).execute(
            IngestionRequestDTO(file_paths=(source,))
        )

    assert first_vlm.calls == 2
    assert second_vlm.calls == 0
    assert result.chunks_indexed == 0
    assert result.skipped_duplicates == 1


def test_persistence_logs_never_leak_paths_hashes_or_prompt_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    images = _images(tmp_path, 2)
    source = _files(tmp_path, 1)[0]
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    settings = _settings(tmp_path)
    file_hash = compute_file_sha256(str(source))

    with caplog.at_level(logging.DEBUG):
        _use_case(
            settings, PerFileExtractor({"a.pdf": chunks}), Repo(), ScriptedVLM((TABLE, TABLE))
        ).execute(IngestionRequestDTO(file_paths=(source,)))

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert str(tmp_path) not in text
    assert file_hash not in text
    assert file_hash[:12] not in text
    assert "png-" not in text
    assert TABLE not in text


def test_llm_abort_leaves_manifest_open_for_resumption(tmp_path: Path) -> None:
    images = _images(tmp_path, 2)
    source = _files(tmp_path, 1)[0]
    chunks = [_chunk("a.pdf", index, images[index]) for index in range(2)]
    settings = _settings(tmp_path, ingestion_sub_batch_size=1)
    vlm = ScriptedVLM((LLMInferenceError("synthetic timeout"), LLMInferenceError("again")))

    with pytest.raises(LLMInferenceError):
        _use_case(settings, PerFileExtractor({"a.pdf": chunks}), Repo(), vlm).execute(
            IngestionRequestDTO(file_paths=(source,))
        )

    manifest = FileManifestStore(settings).load("tenant-a", _run_id([source]))
    assert manifest is not None
    assert manifest.terminal_state is None
