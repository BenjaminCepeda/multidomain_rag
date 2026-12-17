# Spec anchor: [[spec-contracts-schemas]] §10.3 · [[spec-multimodal-flows]] §8.2
"""Conservative deterministic classifier for visual chunks.

No VLM calls. When in doubt, the image remains analyzable.
"""

from __future__ import annotations

import re

from src.domain.models.visual import VisualClassification, VisualKind, VisualTreatment

_TABLE_HINTS = ("tabla", "table", "cuadro")
_FORMULA_HINTS = (
    "formula",
    "fórmula",
    "ecuacion",
    "ecuación",
    "equation",
    "expresion",
    "expresión",
)
_CHART_HINTS = (
    "grafico",
    "gráfico",
    "grafica",
    "gráfica",
    "chart",
    "plot",
    "curva",
    "tendencia",
    "histograma",
    "diagrama de barras",
)
_GENERIC_TITLE_RE = re.compile(r"^imagen en la pagina\s+\d+$", re.IGNORECASE)

_SMALL_IMAGE_AREA = 96 * 96
_SMALL_IMAGE_BYTES = 8_000


def _has_any(text: str, hints: tuple[str, ...]) -> bool:
    lower = text.lower()
    return any(hint in lower for hint in hints)


def classify_visual(
    *,
    image_title: str,
    surrounding_text_context: str,
    page_heading: str,
    width: int,
    height: int,
    image_bytes: int,
) -> VisualClassification:
    """Classify a visual asset conservatively.

    Decorative is returned only for clearly non-analytic assets. Unknown/figure
    visuals remain eligible for deep VLM analysis.
    """
    title = (image_title or "").strip()
    context = (surrounding_text_context or "").strip()
    heading = (page_heading or "").strip()
    signal_text = " ".join(part for part in (title, context, heading) if part)
    generic_title = bool(_GENERIC_TITLE_RE.match(title)) or not title
    has_external_text = bool(context or heading) or not generic_title

    if _has_any(signal_text, _TABLE_HINTS):
        return VisualClassification(
            visual_kind=VisualKind.TABLE,
            treatment=VisualTreatment.STRUCTURED_EXTRACT,
            confidence=0.85,
            reason="caption_or_context_table_hint",
            extracted_title_or_caption=title or None,
            context_window=context or None,
        )

    if _has_any(signal_text, _FORMULA_HINTS):
        return VisualClassification(
            visual_kind=VisualKind.FORMULA,
            treatment=VisualTreatment.STRUCTURED_EXTRACT,
            confidence=0.85,
            reason="caption_or_context_formula_hint",
            extracted_title_or_caption=title or None,
            context_window=context or None,
        )

    if _has_any(signal_text, _CHART_HINTS):
        return VisualClassification(
            visual_kind=VisualKind.CHART,
            treatment=VisualTreatment.STRUCTURED_EXTRACT,
            confidence=0.8,
            reason="caption_or_context_chart_hint",
            extracted_title_or_caption=title or None,
            context_window=context or None,
        )

    area = max(0, width) * max(0, height)
    clearly_small = area <= _SMALL_IMAGE_AREA or image_bytes <= _SMALL_IMAGE_BYTES
    if generic_title and not context and not heading and clearly_small:
        return VisualClassification(
            visual_kind=VisualKind.DECORATIVE,
            treatment=VisualTreatment.SKIP_DECORATIVE,
            confidence=0.9,
            reason="small_image_no_context_generic_title",
            extracted_title_or_caption=None,
            context_window=None,
        )

    if not has_external_text:
        # Embedded title/caption possible inside image; keep analyzable (conservative).
        return VisualClassification(
            visual_kind=VisualKind.UNKNOWN,
            treatment=VisualTreatment.VLM_DEEP_ANALYSIS,
            confidence=0.45,
            reason="no_external_text_visual_title_may_be_embedded",
            extracted_title_or_caption=None,
            context_window=context or None,
        )

    return VisualClassification(
        visual_kind=VisualKind.FIGURE,
        treatment=VisualTreatment.VLM_DEEP_ANALYSIS,
        confidence=0.6,
        reason="default_analytic_figure",
        extracted_title_or_caption=title or None,
        context_window=context or None,
    )
