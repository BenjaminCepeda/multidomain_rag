"""Unit tests for conservative visual classification (SAD-03 §10.3, SAD-04 §8.2)."""

from src.domain.models.visual import VisualKind, VisualTreatment
from src.domain.services.visual_classifier import classify_visual


def test_classifies_table_by_caption_hint() -> None:
    result = classify_visual(
        image_title="Tabla 2: Parametros electricos",
        surrounding_text_context="Valores nominales del motor.",
        page_heading="Especificaciones",
        width=800,
        height=400,
        image_bytes=50_000,
    )

    assert result.visual_kind == VisualKind.TABLE
    assert result.treatment == VisualTreatment.STRUCTURED_EXTRACT
    assert result.confidence >= 0.7


def test_classifies_formula_by_caption_hint() -> None:
    result = classify_visual(
        image_title="Ecuacion 1: Ley de Ohm",
        surrounding_text_context="Donde V es voltaje y I corriente.",
        page_heading="Fundamentos",
        width=600,
        height=120,
        image_bytes=20_000,
    )

    assert result.visual_kind == VisualKind.FORMULA
    assert result.treatment == VisualTreatment.STRUCTURED_EXTRACT


def test_classifies_chart_by_caption_hint() -> None:
    result = classify_visual(
        image_title="Grafico 3: Tendencia de temperatura",
        surrounding_text_context="El eje X muestra tiempo.",
        page_heading="Resultados",
        width=900,
        height=500,
        image_bytes=80_000,
    )

    assert result.visual_kind == VisualKind.CHART
    assert result.treatment == VisualTreatment.STRUCTURED_EXTRACT


def test_marks_decorative_only_when_clearly_non_analytic() -> None:
    result = classify_visual(
        image_title="Imagen en la pagina 1",
        surrounding_text_context="",
        page_heading="",
        width=64,
        height=64,
        image_bytes=1_200,
    )

    assert result.visual_kind == VisualKind.DECORATIVE
    assert result.treatment == VisualTreatment.SKIP_DECORATIVE


def test_does_not_mark_decorative_when_in_doubt() -> None:
    result = classify_visual(
        image_title="Imagen en la pagina 1",
        surrounding_text_context="",
        page_heading="",
        width=800,
        height=600,
        image_bytes=60_000,
    )

    assert result.visual_kind != VisualKind.DECORATIVE
    assert result.treatment != VisualTreatment.SKIP_DECORATIVE


def test_embedded_title_without_external_text_is_marked_unknown_analytic() -> None:
    result = classify_visual(
        image_title="Imagen en la pagina 2",
        surrounding_text_context="",
        page_heading="",
        width=700,
        height=500,
        image_bytes=40_000,
    )

    assert result.visual_kind in {VisualKind.FIGURE, VisualKind.UNKNOWN}
    assert result.treatment == VisualTreatment.VLM_DEEP_ANALYSIS
    assert result.reason
