"""TDD: durable tenant-partitioned manifest storage (P3.A)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.domain.exceptions.core_errors import PersistenceIntegrityError
from src.domain.services.hierarchical_persistence import (
    COMMIT_COMMITTED,
    IngestionRunManifest,
    ManifestHeader,
    SubBatchIdentity,
    SubBatchRecord,
    VisualMaturityLedger,
)
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.ingestion_manifest import (
    EVENTS_FILE,
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)

TENANT = "tenant-a"
RUN = "run123abc"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_files_path=str(tmp_path),
        processed_files_path="processed",
    )


def _header(*, tenant: str = TENANT, run: str = RUN) -> ManifestHeader:
    return ManifestHeader(
        tenant_id=tenant,
        run_id=run,
        source_digest="a" * 64,
        policy_version="1.1.0",
        transform_version="1.0.0",
    )


def _record(
    *, sub: int = 0, window: int = 0, chunk_ids: tuple[str, ...] = ("c1",)
) -> SubBatchRecord:
    return SubBatchRecord.create(
        identity=SubBatchIdentity(
            tenant_id=TENANT,
            run_id=RUN,
            window_index=window,
            attempt=0,
            sub_batch_index=sub,
        ),
        chunk_ids=chunk_ids,
        persisted=len(chunk_ids),
        maturity=VisualMaturityLedger(enriched=len(chunk_ids)),
        state=COMMIT_COMMITTED,
    )


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "processed" / TENANT / "runs" / RUN


def test_header_roundtrip_is_idempotent(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    header = _header()
    store.save_header(header)
    store.save_header(header)

    manifest = store.load(TENANT, RUN)
    assert manifest is not None
    assert manifest.header == header
    assert manifest.records == ()


def test_checkpoint_registry_appends_and_reads_last_committed(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())
    registry = FileCheckpointRegistry(store)
    first = _record(sub=0)
    second = _record(sub=1, chunk_ids=("c2",))
    registry.register(first)
    registry.register(second)

    assert registry.last_committed(TENANT, RUN) == second
    reloaded = FileManifestStore(_settings(tmp_path)).load(TENANT, RUN)
    assert reloaded is not None
    assert reloaded.records == (first, second)


def test_trailing_partial_line_from_crash_is_discarded(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())
    registry = FileCheckpointRegistry(store)
    record = _record()
    registry.register(record)
    with (_run_dir(tmp_path) / EVENTS_FILE).open("ab") as handle:
        handle.write(b'{"identity":')

    manifest = store.load(TENANT, RUN)
    assert manifest is not None
    assert manifest.records == (record,)
    assert manifest.corrupt_records == 0


def test_interior_corrupt_line_is_counted(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())
    registry = FileCheckpointRegistry(store)
    registry.register(_record(sub=0))
    events = _run_dir(tmp_path) / EVENTS_FILE
    lines = events.read_text(encoding="utf-8").splitlines()
    events.write_text("\n".join(["not-json", *lines]) + "\n", encoding="utf-8")
    registry.register(_record(sub=1, chunk_ids=("c2",)))

    manifest = store.load(TENANT, RUN)
    assert manifest is not None
    assert manifest.corrupt_records == 1
    assert len(manifest.records) == 2


def test_tenants_are_partitioned_and_never_reused(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())

    assert store.load("tenant-b", RUN) is None


def test_cross_tenant_header_is_rejected(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    foreign = tmp_path / "processed" / "tenant-b" / "runs" / RUN
    foreign.mkdir(parents=True)
    (foreign / "header.json").write_text(
        '{"tenant_id": "tenant-a", "run_id": "run123abc", "source_digest": "'
        + "a" * 64
        + '", "policy_version": "1.1.0", "transform_version": "1.0.0", "generation": 0}',
        encoding="utf-8",
    )

    with pytest.raises(PersistenceIntegrityError):
        store.load("tenant-b", RUN)


def test_terminal_state_is_idempotent_and_conflicts_are_rejected(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())
    store.close_run(TENANT, RUN, "completed")
    store.close_run(TENANT, RUN, "completed")

    manifest = store.load(TENANT, RUN)
    assert manifest is not None
    assert manifest.terminal_state == "completed"

    with pytest.raises(PersistenceIntegrityError):
        store.close_run(TENANT, RUN, "aborted")


def test_unsafe_identifiers_are_rejected(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))

    with pytest.raises(ValueError):
        store.load("../escape", RUN)


def test_persistence_logs_never_expose_paths_or_hashes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = FileManifestStore(_settings(tmp_path))
    registry = FileCheckpointRegistry(store)
    verifier = ManifestIntegrityVerifier()
    with caplog.at_level(logging.DEBUG):
        store.save_header(_header())
        registry.register(_record())
        manifest = store.load(TENANT, RUN)
        assert manifest is not None
        verifier.verify(manifest)
        store.close_run(TENANT, RUN, "completed")

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert str(tmp_path) not in text
    assert "a" * 64 not in text
    assert "c1" not in text


def test_integrity_verifier_reports_loaded_manifest(tmp_path: Path) -> None:
    store = FileManifestStore(_settings(tmp_path))
    store.save_header(_header())
    FileCheckpointRegistry(store).register(_record())
    manifest: IngestionRunManifest | None = store.load(TENANT, RUN)
    assert manifest is not None

    report = ManifestIntegrityVerifier().verify(manifest)
    assert report.is_valid
    assert report.trusted_sub_batches == 1
