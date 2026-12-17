"""Unit tests for the UI state presenter."""

from __future__ import annotations

from types import SimpleNamespace

from src.presentation.ui_state_presenter import UIStatePresenter


def test_build_status_reports_all_services() -> None:
    ctx = SimpleNamespace()
    ctx.llm = SimpleNamespace(health_check=lambda: True)
    ctx.vector_repo = SimpleNamespace(has_data=lambda: True, count=lambda: 7)
    ctx.embedding = SimpleNamespace(model_name=lambda: "bge-m3", dimension=lambda: 1024)

    presenter = UIStatePresenter(ctx)  # type: ignore[arg-type]
    status = presenter.build_status()

    assert "LM Studio: Disponible" in status
    assert "Qdrant: Conectado (7 fragmentos)" in status
    assert "Embeddings: bge-m3 (1024 dims)" in status


def test_build_status_reports_empty_and_errors() -> None:
    class FailingRepo:
        def has_data(self) -> bool:
            raise RuntimeError("boom")

    ctx = SimpleNamespace()
    ctx.llm = SimpleNamespace(health_check=lambda: False)
    ctx.vector_repo = FailingRepo()
    ctx.embedding = SimpleNamespace(model_name=lambda: "m", dimension=lambda: 4)

    presenter = UIStatePresenter(ctx)  # type: ignore[arg-type]
    status = presenter.build_status()

    assert "LM Studio: No disponible" in status
    assert "Qdrant: Error" in status
    assert "Embeddings: m (4 dims)" in status
