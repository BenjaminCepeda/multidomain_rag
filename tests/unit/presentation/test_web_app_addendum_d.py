"""TDD: SAD-16 Adenda D — UI projects only durable completion state (Zero-Log)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.application.dtos.ingestion_dtos import IngestionResultDTO
from src.presentation.web_app import UserInterfaceApplication
from tests.unit.presentation.test_web_app import _ctx


def _result(**overrides: object) -> IngestionResultDTO:
    base: dict[str, object] = dict(
        documents_processed=1,
        chunks_indexed=60,
        skipped_duplicates=0,
        failed_files=(),
        duration_seconds=12.5,
        tenant_id="default",
        run_id="abc123def456",
        completion_state="partial",
        retention_state="retained_uncommitted",
        integrity_state="ok",
        accounting="square",
        sub_batches_committed=1,
        visual_degraded=12,
        visual_coverage="partial",
        projection_state="loaded",
        reason_code="none",
    )
    base.update(overrides)
    return IngestionResultDTO(**base)  # type: ignore[arg-type]


def test_ui_renders_durable_partial_state_and_counters(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result()
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["/host/private/high-density.pdf"], "auto"))

    text = lines[-1]
    assert "Ingesta iniciada" not in text
    assert "Estado terminal: partial" in text
    assert "Proyeccion: loaded" in text
    assert "Cobertura visual: partial" in text
    assert "Sub-lotes comprometidos: 1" in text
    assert "Exito: no" in text
    assert "/host/private/high-density.pdf" not in text
    assert "high-density.pdf" not in text


def test_ui_never_declares_success_when_zero_committed_units(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result(
        chunks_indexed=0,
        sub_batches_committed=0,
        completion_state="quarantined",
        retention_state="retained_quarantine",
        projection_state="not_loaded",
        visual_coverage="quarantined",
        reason_code="quarantined",
        failed_files=("/host/private/secret-name.pdf",),
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["/host/private/secret-name.pdf"], "auto"))
    text = lines[-1]

    assert "Estado terminal: quarantined" in text
    assert "Proyeccion: not_loaded" in text
    assert "Motivo: quarantined" in text
    assert "Exito: no" in text
    assert "no cargado" in text.lower()
    assert "secret-name.pdf" not in text
    assert "/host/private/secret-name.pdf" not in text


def test_ui_renders_loaded_only_with_committed_square_positive_evidence(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result(
        completion_state="committed",
        retention_state="cleaned_committed",
        projection_state="loaded",
        visual_coverage="complete",
        reason_code="none",
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["manual.pdf"], "auto"))
    text = lines[-1]

    assert "Estado terminal: committed" in text
    assert "Proyeccion: loaded" in text
    assert "Exito: si" in text


def test_ui_handles_legacy_result_without_durable_fields(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = SimpleNamespace(
        documents_processed=0,
        chunks_indexed=0,
        skipped_duplicates=0,
        failed_files=("/host/private/legacy.pdf",),
        duration_seconds=0.1,
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["legacy.pdf"], "auto"))
    text = lines[-1]

    assert "Estado terminal: unknown" in text
    assert "Proyeccion: not_loaded" in text
    assert "Exito: no" in text
    assert "legacy.pdf" not in text
