"""Unit tests for structured visual representation (SAD-03 §10.4, SAD-04 §8.2)."""

from src.domain.models.visual import VisualKind
from src.domain.services.visual_representation import build_visual_representation


def test_table_representation_preserves_markdown_rows() -> None:
    rep = build_visual_representation(
        visual_kind=VisualKind.TABLE,
        image_title="Tabla 1: Parametros",
        context_window="Valores nominales.",
        page_text="",
        table_markdown="| Param | Valor |\n| --- | --- |\n| V | 5V |\n| I | 1A |",
    )

    assert rep["representation_type"] == "table"
    assert rep["table_markdown"].startswith("| Param | Valor |")
    assert "| I | 1A |" in rep["table_markdown"]
    assert rep["degraded"] is False


def test_table_representation_degrades_when_structure_missing() -> None:
    rep = build_visual_representation(
        visual_kind=VisualKind.TABLE,
        image_title="Tabla 2: Datos",
        context_window="",
        page_text="",
        table_markdown=None,
    )

    assert rep["representation_type"] == "table"
    assert rep["degraded"] is True
    assert rep["degradation_reason"] == "table_structure_unavailable"


def test_formula_representation_extracts_variables_from_context() -> None:
    rep = build_visual_representation(
        visual_kind=VisualKind.FORMULA,
        image_title="Ecuacion 1",
        context_window="Donde V es voltaje [V] e I es corriente [A].",
        page_text="V = I * R",
        table_markdown=None,
    )

    assert rep["representation_type"] == "formula"
    assert "V" in rep["latex"]
    assert any(v["name"] == "V" for v in rep["variables"])
    assert rep["degraded"] is False


def test_chart_representation_is_structured_and_traceable() -> None:
    rep = build_visual_representation(
        visual_kind=VisualKind.CHART,
        image_title="Grafico 2: Temperatura vs tiempo",
        context_window="El eje X muestra tiempo en segundos y el eje Y temperatura.",
        page_text="",
        table_markdown=None,
    )

    assert rep["representation_type"] == "chart"
    assert rep["what_it_measures"]
    assert rep["degraded"] is True  # axes/trend not fully confirmed from pixels
    assert rep["degradation_reason"] == "chart_data_not_structured"
