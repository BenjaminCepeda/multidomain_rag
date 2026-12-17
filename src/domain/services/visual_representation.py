# Spec anchor: [[spec-contracts-schemas]] §10.4 · [[spec-multimodal-flows]] §8.2
"""Deterministic structured representation builders for visual types.

This module does not perform OCR/VLM. It builds contract-shaped representations
from available local evidence and degrades explicitly when structure is missing.
"""

from __future__ import annotations

import re
from typing import Any

from src.domain.models.visual import VisualKind

_VAR_RE = re.compile(
    r"\b([A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-z0-9_]*)\s+es\s+([^,.;\n]+?)(?:\s*\[([^\]]+)\])?(?=[,.;\n]|$)",
    re.IGNORECASE,
)
_EQUATION_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9_]*\s*=\s*[^.\n]{2,80})")


def _variables_from_context(context: str) -> list[dict[str, str]]:
    variables: list[dict[str, str]] = []
    seen: set[str] = set()
    for match in _VAR_RE.finditer(context):
        name = match.group(1).strip()
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        item: dict[str, str] = {"name": name, "meaning": match.group(2).strip()}
        unit = (match.group(3) or "").strip()
        if unit:
            item["unit"] = unit
        variables.append(item)
    return variables


def _formula_latex(context_window: str, page_text: str) -> str | None:
    for source in (context_window, page_text):
        match = _EQUATION_RE.search(source or "")
        if match:
            return match.group(1).strip()
    return None


def _chart_axes_hint(context_window: str) -> str:
    lower = (context_window or "").lower()
    hints: list[str] = []
    if "eje x" in lower or "x axis" in lower:
        hints.append("eje X mencionado en contexto")
    if "eje y" in lower or "y axis" in lower:
        hints.append("eje Y mencionado en contexto")
    if "leyenda" in lower or "legend" in lower:
        hints.append("leyenda mencionada en contexto")
    return "; ".join(hints)


def build_visual_representation(
    *,
    visual_kind: VisualKind,
    image_title: str,
    context_window: str,
    page_text: str,
    table_markdown: str | None,
) -> dict[str, Any]:
    """Build a contract-shaped structured representation with traceable degradation."""
    kind = visual_kind.value

    if visual_kind == VisualKind.TABLE:
        markdown = (table_markdown or "").strip()
        if markdown:
            rows = [line for line in markdown.splitlines() if line.strip().startswith("|")]
            return {
                "representation_type": "table",
                "table_markdown": markdown,
                "row_count": max(0, len(rows) - 2) if rows else 0,
                "degraded": False,
                "degradation_reason": "",
            }
        return {
            "representation_type": "table",
            "table_markdown": "",
            "row_count": 0,
            "degraded": True,
            "degradation_reason": "table_structure_unavailable",
        }

    if visual_kind == VisualKind.FORMULA:
        latex = _formula_latex(context_window, page_text)
        variables = _variables_from_context(context_window)
        degraded = latex is None
        return {
            "representation_type": "formula",
            "latex": latex or "",
            "variables": variables,
            "degraded": degraded,
            "degradation_reason": "formula_not_structured" if degraded else "",
        }

    if visual_kind == VisualKind.CHART:
        axes_hint = _chart_axes_hint(context_window)
        return {
            "representation_type": "chart",
            "what_it_measures": (image_title or "").strip() or "grafico sin titulo",
            "axes_or_legend": axes_hint or "no_determinado_desde_contexto",
            "main_trend_or_finding": "no_determinado_sin_analisis_visual",
            "degraded": True,
            "degradation_reason": "chart_data_not_structured",
        }

    if visual_kind == VisualKind.DECORATIVE:
        return {
            "representation_type": "decorative",
            "degraded": False,
            "degradation_reason": "",
        }

    return {
        "representation_type": kind,
        "title_or_caption": (image_title or "").strip(),
        "degraded": False,
        "degradation_reason": "",
    }
