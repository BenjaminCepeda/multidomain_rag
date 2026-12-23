"""TDD: durable tenant-partitioned contention diagnostics (P3.C)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.domain.models.visual_contention import (
    CONTENTION_PAUSE_APPLIED,
    CONTENTION_REASON_LATENCY_TREND,
    CONTENTION_STATE_ELEVATED,
    CONTENTION_STATE_NOMINAL,
    CONTENTION_VISUAL_SAMPLE,
    ContentionEvent,
    VisualSampleDimensions,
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


def _pause() -> ContentionEvent:
    return ContentionEvent(
        kind=CONTENTION_PAUSE_APPLIED,
        reason=CONTENTION_REASON_LATENCY_TREND,
        duration_ms=50.0,
        budget_ms=100.0,
        spent_ms=50.0,
        dimensions=VisualSampleDimensions(
            image_bytes=10,
            image_pixels=100,
            payload_bytes=20,
            context_chars=5,
            output_tokens=1,
        ),
    )


def _sample() -> ContentionEvent:
    return ContentionEvent(kind=CONTENTION_VISUAL_SAMPLE, latency_ms=90.0)


def _diagnostics_path(tmp_path: Path, tenant: str = "tenant-a") -> Path:
    return tmp_path / "processed" / tenant / DIAGNOSTICS_DIR / CONTENTION_FILE


def test_events_persist_and_reload_after_restart(tmp_path: Path) -> None:
    first = FileContentionDiagnostics(_settings(tmp_path))
    first.record("tenant-a", _pause())
    first.record("tenant-a", _sample())

    restarted = FileContentionDiagnostics(_settings(tmp_path))
    snapshot = restarted.snapshot("tenant-a")

    assert snapshot.events == 2
    assert snapshot.state == CONTENTION_STATE_ELEVATED
    assert _diagnostics_path(tmp_path).is_file()


def test_tenants_are_isolated(tmp_path: Path) -> None:
    diagnostics = FileContentionDiagnostics(_settings(tmp_path))
    diagnostics.record("tenant-a", _pause())

    assert diagnostics.snapshot("tenant-b").state == CONTENTION_STATE_NOMINAL
    assert diagnostics.snapshot("tenant-b").events == 0
    assert not _diagnostics_path(tmp_path, "tenant-b").exists()


def test_trailing_partial_line_is_discarded(tmp_path: Path) -> None:
    diagnostics = FileContentionDiagnostics(_settings(tmp_path))
    diagnostics.record("tenant-a", _pause())
    with _diagnostics_path(tmp_path).open("ab") as handle:
        handle.write(b'{"kind":')

    restarted = FileContentionDiagnostics(_settings(tmp_path))
    snapshot = restarted.snapshot("tenant-a")

    assert snapshot.events == 1
    assert snapshot.state == CONTENTION_STATE_ELEVATED


def test_diagnostics_logs_never_expose_paths_or_dimensions(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    diagnostics = FileContentionDiagnostics(_settings(tmp_path))
    with caplog.at_level(logging.DEBUG):
        diagnostics.record("tenant-a", _pause())
        diagnostics.snapshot("tenant-a")

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert str(tmp_path) not in text
    assert "image_bytes" not in text
    assert "tenant-a" not in text
