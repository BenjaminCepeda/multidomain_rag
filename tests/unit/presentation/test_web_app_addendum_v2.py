"""TDD: SAD-16 Adenda D v2 — UI projects the durable catalog state (Zero-Log).

Red battery for the corrected render: catalog success is bound to the
projection state (loaded ⇔ durable BASE commitment), completion is reported
separately and visual coverage is explicit. Legacy DTOs without durable
fields degrade to unknown / not loaded.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from src.application.dtos.ingestion_dtos import IngestionResultDTO
from src.presentation.web_app import UserInterfaceApplication
from tests.unit.presentation.test_web_app import _ctx


def _result(**overrides: object) -> IngestionResultDTO:
    base: dict[str, object] = dict(
        documents_processed=1,
        chunks_indexed=489,
        skipped_duplicates=0,
        failed_files=(),
        duration_seconds=12.5,
        tenant_id="default",
        run_id="abc123def456",
        completion_state="partial",
        retention_state="retained_uncommitted",
        integrity_state="ok",
        accounting="square",
        sub_batches_committed=2,
        visual_degraded=3,
        visual_deferred=0,
        visual_coverage="partial",
        projection_state="loaded",
        reason_code="none",
    )
    base.update(overrides)
    return IngestionResultDTO(**base)  # type: ignore[arg-type]


def test_ui_reports_loaded_catalog_with_partial_completion_not_false_negative(
    tmp_path: Path,
) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result()
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["/host/private/high-density.pdf"], "auto"))
    text = lines[-1]

    assert "Ingesta iniciada" not in text
    assert "Estado terminal: partial" in text
    assert "Catalogo: cargado" in text
    assert "Exito: si" in text
    assert "Cobertura visual: partial" in text
    assert "Items visuales degradados: 3" in text
    assert "/host/private/high-density.pdf" not in text
    assert "high-density.pdf" not in text


def test_ui_never_reports_loaded_catalog_without_base_commitment(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result(
        chunks_indexed=0,
        sub_batches_committed=0,
        completion_state="quarantined",
        retention_state="retained_quarantine",
        projection_state="not_loaded",
        reason_code="quarantined_without_base",
        visual_coverage="quarantined",
        failed_files=("controlled_exception",),
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["/host/private/secret.pdf"], "auto"))
    text = lines[-1]

    assert "Estado terminal: quarantined" in text
    assert "Catalogo: no cargado" in text
    assert "Exito: no" in text
    assert "Motivo: quarantined_without_base" in text
    assert "Archivos fallidos: 1" in text
    assert "controlled_exception" not in text
    assert "secret.pdf" not in text


def test_ui_reports_deferred_visual_coverage_with_loaded_catalog(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = _result(
        completion_state="partial",
        projection_state="loaded",
        visual_coverage="deferred",
        visual_deferred=71,
        visual_degraded=0,
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["moderate.pdf"], "auto"))
    text = lines[-1]

    assert "Catalogo: cargado" in text
    assert "Exito: si" in text
    assert "Cobertura visual: deferred" in text
    assert "Items visuales diferidos: 71" in text


def test_ui_handles_legacy_result_without_durable_fields(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.ingest_use_case.execute.return_value = SimpleNamespace(
        documents_processed=0,
        chunks_indexed=0,
        skipped_duplicates=0,
        failed_files=("controlled_exception",),
        duration_seconds=0.1,
    )
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    lines = list(app.run_ingestion(["legacy.pdf"], "auto"))
    text = lines[-1]

    assert "Estado terminal: unknown" in text
    assert "Catalogo: no cargado" in text
    assert "Exito: no" in text
    assert "legacy.pdf" not in text
