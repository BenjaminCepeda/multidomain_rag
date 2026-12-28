# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 (Adenda E)
"""TDD RED: contention purge and external deletion detection without process restart."""

from __future__ import annotations

from pathlib import Path

from src.domain.models.visual_contention import (
    CONTENTION_BUDGET_EXHAUSTED,
    CONTENTION_REASON_BUDGET_EXHAUSTED,
    CONTENTION_STATE_BUDGET_EXHAUSTED,
    CONTENTION_STATE_NOMINAL,
    ContentionEvent,
)
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.contention_diagnostics import (
    CONTENTION_FILE,
    DIAGNOSTICS_DIR,
    FileContentionDiagnostics,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_files_path=str(tmp_path),
        processed_files_path="processed",
        tenant_id="tenant-a",
    )


def _exhausted() -> ContentionEvent:
    return ContentionEvent(
        kind=CONTENTION_BUDGET_EXHAUSTED,
        reason=CONTENTION_REASON_BUDGET_EXHAUSTED,
        budget_ms=100.0,
        spent_ms=100.0,
    )


def _path(settings: Settings, tenant: str) -> Path:
    return (
        settings.data_root
        / settings.processed_files_path
        / tenant
        / DIAGNOSTICS_DIR
        / CONTENTION_FILE
    )


def test_external_deletion_without_restart_resets_in_memory_contention(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    diag = FileContentionDiagnostics(settings)
    diag.record("tenant-a", _exhausted())
    assert diag.snapshot("tenant-a").state == CONTENTION_STATE_BUDGET_EXHAUSTED

    # Manual deletion of run diagnostics on disk, no process restart.
    path = _path(settings, "tenant-a")
    assert path.is_file()
    path.unlink()

    assert diag.snapshot("tenant-a").state == CONTENTION_STATE_NOMINAL
    assert diag._memory.events("tenant-a") == ()


def test_purge_tenant_runs_isolates_other_tenants(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    diag = FileContentionDiagnostics(settings)
    diag.record("tenant-a", _exhausted())
    diag.record("tenant-b", _exhausted())
    assert diag.snapshot("tenant-b").state == CONTENTION_STATE_BUDGET_EXHAUSTED

    diag.purge_tenant_runs("tenant-a")

    assert diag.snapshot("tenant-a").state == CONTENTION_STATE_NOMINAL
    assert not _path(settings, "tenant-a").exists()
    assert diag.snapshot("tenant-b").state == CONTENTION_STATE_BUDGET_EXHAUSTED
    assert _path(settings, "tenant-b").is_file()
