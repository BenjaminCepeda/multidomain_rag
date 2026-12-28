# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 (Adenda E)
"""TDD RED: ManageSourcesUseCase orchestrates isolated purge invalidation (Zero-Log)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.use_cases.manage_sources import ManageSourcesUseCase
from src.domain.exceptions.core_errors import VectorStorageError
from src.domain.ports.vector_repository import IVectorRepository
from src.infrastructure.config.settings import Settings


class _Repo(IVectorRepository):
    def __init__(self) -> None:
        self.sources: list[str] = []
        self.cleared = False
        self.clear_error: Exception | None = None

    def ensure_collection(self, vector_dim: int) -> None:
        return None

    def upsert(self, chunks, vectors) -> None:
        raise AssertionError("upsert must not be called")

    def search(self, query_vector, limit, min_score):
        raise AssertionError("search must not be called")

    def count(self) -> int:
        return len(self.sources)

    def exists_by_id(self, chunk_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        return False

    def clear(self) -> None:
        if self.clear_error is not None:
            raise self.clear_error
        self.cleared = True
        self.sources = []

    def list_sources(self) -> list[str]:
        return list(self.sources)

    def delete_by_source(self, source: str) -> None:
        self.sources = [s for s in self.sources if s != source]


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        raw_files_path="raw",
        extracted_images_path="extracted_images",
        processed_files_path="processed",
        tenant_id="tenant-alpha",
    )


def test_clear_all_invalidates_run_state_and_runtime_state_in_order(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(tmp_path)
    settings.raw_files_dir.mkdir(parents=True)
    (settings.raw_files_dir / "SECRET_MANUAL_4412.pdf").write_bytes(b"%PDF")
    repo = _Repo()
    repo.sources = ["SECRET_MANUAL_4412.pdf"]
    calls: list[str] = []

    class _RunPurger:
        def purge_tenant_runs(self, tenant_id: str) -> None:
            calls.append(f"runs:{tenant_id}")

    class _RuntimeInvalidator:
        def invalidate_runtime_state(self, tenant_id: str) -> None:
            calls.append(f"runtime:{tenant_id}")

    uc = ManageSourcesUseCase(
        repository=repo,
        settings=settings,
        run_state_purgers=(_RunPurger(),),
        runtime_invalidators=(_RuntimeInvalidator(),),
    )
    with caplog.at_level(logging.INFO):
        uc.clear_all()

    assert repo.cleared is True
    assert not (settings.raw_files_dir / "SECRET_MANUAL_4412.pdf").exists()
    assert calls == ["runs:tenant-alpha", "runtime:tenant-alpha"]
    assert "SECRET_MANUAL_4412" not in caplog.text
    assert str(tmp_path) not in caplog.text
    assert "PURGE_INVALIDATION" in caplog.text


def test_clear_all_isolates_failing_invalidator_without_aborting_cascade(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings = _settings(tmp_path)
    repo = _Repo()
    repo.sources = ["manual.pdf"]
    calls: list[str] = []

    class _BrokenPurger:
        def purge_tenant_runs(self, tenant_id: str) -> None:
            raise RuntimeError("disk busy")

    class _HealthyInvalidator:
        def invalidate_runtime_state(self, tenant_id: str) -> None:
            calls.append(tenant_id)

    uc = ManageSourcesUseCase(
        repository=repo,
        settings=settings,
        run_state_purgers=(_BrokenPurger(),),
        runtime_invalidators=(_HealthyInvalidator(),),
    )
    with caplog.at_level(logging.INFO):
        uc.clear_all()

    assert calls == ["tenant-alpha"]
    assert "disk busy" not in caplog.text
    assert "PURGE_INVALIDATION" in caplog.text
    assert "error_type=RuntimeError" in caplog.text


def test_clear_all_does_not_invalidate_when_vector_purge_fails(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    repo = _Repo()
    repo.sources = ["manual.pdf"]
    repo.clear_error = VectorStorageError("qdrant down")
    calls: list[str] = []

    class _Invalidator:
        def invalidate_runtime_state(self, tenant_id: str) -> None:
            calls.append(tenant_id)

    uc = ManageSourcesUseCase(
        repository=repo,
        settings=settings,
        runtime_invalidators=(_Invalidator(),),
    )
    with pytest.raises(VectorStorageError):
        uc.clear_all()

    assert calls == []
