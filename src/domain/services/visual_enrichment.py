# Spec anchor: [[spec-contracts-schemas]] §10.4/§10.7 · [[spec-multimodal-flows]] §8.2/§8.6
"""VLM-based visual enrichment over the Fase 3 structured-representation contract.

This service uses the LLM vision port to extract structured meaning from pixels.
It is best-effort: any failure degrades with a traceable reason and never raises.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

from src.domain.exceptions.core_errors import LLMInferenceError, UnsupportedVisionModelError
from src.domain.models.document import ManualChunk
from src.domain.models.visual import VisualKind
from src.domain.services.visual_enrichment_policy import VLM_ENRICHMENT_POLICY_VERSION


class _VisionEngine(Protocol):
    def analyze_image(self, image_path: str, question: str | None = None) -> str: ...


_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
_LATEX_LINE_RE = re.compile(r"(?:LATEX|LaTeX|latex)\s*:\s*(.+)", re.IGNORECASE)
_VAR_LINE_RE = re.compile(
    r"^[-*]\s*([A-Za-zÁÉÍÓÚÜÑáéíóúüñ][A-Za-z0-9_]*)\s*:\s*([^,\[\n]+?)(?:\s*\[([^\]]+)\])?\s*$"
)
_FIELD_RES = {
    "what_it_measures": re.compile(r"(?:QUE_MIDE|WHAT_IT_MEASURES)\s*:\s*(.+)", re.IGNORECASE),
    "axes_or_legend": re.compile(
        r"(?:EJES_O_LEYENDA|EJES|AXES_OR_LEGEND|AXES)\s*:\s*(.+)", re.IGNORECASE
    ),
    "main_trend_or_finding": re.compile(
        r"(?:HALLAZGO|TENDENCIA|MAIN_TREND_OR_FINDING|FINDING)\s*:\s*(.+)", re.IGNORECASE
    ),
}


def _prompt_for(visual_kind: VisualKind, image_title: str, context_window: str) -> str:
    base = (
        "Analiza SOLO esta imagen. No inventes datos. "
        "Si algo no es legible o no está presente, indica no_determinado. "
        f"Titulo/caption: {image_title or 'sin titulo'}. "
        f"Contexto cercano del documento: {context_window or 'sin contexto'}.\n"
    )
    if visual_kind == VisualKind.TABLE:
        return base + (
            "Extrae la tabla completa en Markdown. "
            "Responde únicamente con la tabla Markdown (filas y columnas)."
        )
    if visual_kind == VisualKind.FORMULA:
        return base + (
            "Extrae la fórmula principal en LaTeX y las variables visibles. "
            "Formato exacto:\nLATEX: <formula>\nVARIABLES:\n"
            "- <nombre>: <significado> [<unidad opcional>]"
        )
    if visual_kind == VisualKind.CHART:
        return base + (
            "Resume el gráfico de forma estructurada. Formato exacto:\n"
            "QUE_MIDE: ...\nEJES_O_LEYENDA: ...\nHALLAZGO: ..."
        )
    return base + "Describe brevemente el contenido visual visible."


def _extract_markdown_table(text: str) -> str | None:
    lines = [line.rstrip() for line in (text or "").splitlines()]
    # find separator line
    for i, line in enumerate(lines):
        if not _TABLE_SEP_RE.match(line.strip()):
            continue
        # collect contiguous table lines around separator
        start = i
        while start > 0 and lines[start - 1].strip().startswith("|"):
            start -= 1
        end = i + 1
        while end < len(lines) and lines[end].strip().startswith("|"):
            end += 1
        block = [ln.strip() for ln in lines[start:end] if ln.strip().startswith("|")]
        if len(block) >= 2:
            return "\n".join(block)
    # fallback: any pipe lines with at least 2 rows
    pipe_lines = [
        ln.strip() for ln in lines if ln.strip().startswith("|") and "|" in ln.strip()[1:]
    ]
    if len(pipe_lines) >= 2 and any("---" in ln for ln in pipe_lines):
        return "\n".join(pipe_lines)
    return None


def _parse_variables(text: str) -> list[dict[str, str]]:
    variables: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in (text or "").splitlines():
        match = _VAR_LINE_RE.match(raw.strip())
        if not match:
            continue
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


def _parse_formula(text: str) -> tuple[str | None, list[dict[str, str]]]:
    raw = (text or "").strip()
    if not raw:
        return None, []
    latex: str | None = None
    for line in raw.splitlines():
        m = _LATEX_LINE_RE.match(line.strip())
        if m:
            candidate = m.group(1).strip().strip("` ")
            if candidate and candidate.lower() != "no_determinado":
                latex = candidate
                break
    if latex is None:
        # fallback: equation-like line
        eq = re.search(r"\b([A-Za-z][A-Za-z0-9_\\^{}()\s]*\s*=\s*[^\n]{2,120})", raw)
        if eq:
            latex = eq.group(1).strip().strip("` ")
    variables = _parse_variables(raw)
    return latex, variables


def _parse_chart(text: str) -> dict[str, str] | None:
    raw = text or ""
    found: dict[str, str] = {}
    for key, pattern in _FIELD_RES.items():
        m = pattern.search(raw)
        if m:
            value = m.group(1).strip()
            if value:
                found[key] = value
    if not found:
        # fallback: if model gave a plain descriptive answer, keep it as finding
        plain = " ".join(line.strip() for line in raw.splitlines() if line.strip())
        if len(plain) >= 12:
            found = {
                "what_it_measures": "no_determinado",
                "axes_or_legend": "no_determinado",
                "main_trend_or_finding": plain[:500],
            }
    if not found:
        return None
    return {
        "what_it_measures": found.get("what_it_measures", "no_determinado"),
        "axes_or_legend": found.get("axes_or_legend", "no_determinado"),
        "main_trend_or_finding": found.get("main_trend_or_finding", "no_determinado"),
    }


def _degraded(
    visual_kind: VisualKind,
    reason: str,
    *,
    image_title: str = "",
) -> dict[str, Any]:
    kind = visual_kind.value
    base: dict[str, Any] = {
        "representation_type": kind if visual_kind != VisualKind.FORMULA else "formula",
        "degraded": True,
        "degradation_reason": reason,
        "source": "vlm",
    }
    if visual_kind == VisualKind.TABLE:
        base.update({"table_markdown": "", "row_count": 0})
    elif visual_kind == VisualKind.FORMULA:
        base.update({"latex": "", "variables": []})
    elif visual_kind == VisualKind.CHART:
        base.update(
            {
                "what_it_measures": image_title or "grafico sin titulo",
                "axes_or_legend": "no_determinado",
                "main_trend_or_finding": "no_determinado",
            }
        )
    return base


def apply_visual_enrichment(chunk: ManualChunk, representation: dict[str, Any]) -> ManualChunk:
    """Return a new ManualChunk with structured visual representation merged in."""

    rep_type = str(representation.get("representation_type") or "")
    degraded = bool(representation.get("degraded", False))
    reason = str(representation.get("degradation_reason") or "")
    source = str(representation.get("source") or "vlm")

    metadata = dict(chunk.metadata)
    metadata["visual_representation_type"] = rep_type or str(
        metadata.get("visual_representation_type", "")
    )
    metadata["visual_degraded"] = degraded
    metadata["degradation_reason"] = reason
    metadata["visual_representation_source"] = source
    metadata["visual_enrichment_policy_version"] = VLM_ENRICHMENT_POLICY_VERSION

    content = chunk.content
    if rep_type == "table":
        table_md = str(representation.get("table_markdown") or "")
        metadata["table_markdown"] = table_md
        if table_md and not degraded:
            marker = "\nTabla (estructura VLM):\n"
            content = content.split("\nTabla (estructura):\n")[0]
            content = content + marker + table_md
    elif rep_type == "formula":
        latex = str(representation.get("latex") or "")
        variables = representation.get("variables") or []
        metadata["latex"] = latex
        if latex and not degraded:
            content = content.split("\nFormula (LaTeX):")[0]
            content += f"\nFormula (LaTeX VLM): {latex}"
        if isinstance(variables, list) and variables:
            rendered: list[str] = []
            for var in variables:
                if isinstance(var, dict):
                    name = str(var.get("name", "")).strip()
                    meaning = str(var.get("meaning", "")).strip()
                    unit = str(var.get("unit", "")).strip()
                    if name:
                        piece = name
                        if meaning:
                            piece += f": {meaning}"
                        if unit:
                            piece += f" [{unit}]"
                        rendered.append(piece)
            if rendered and not degraded:
                content = content.split("\nVariables:")[0]
                content += "\nVariables: " + "; ".join(rendered)
    elif rep_type == "chart":
        measures = str(representation.get("what_it_measures") or "")
        axes = str(representation.get("axes_or_legend") or "")
        finding = str(representation.get("main_trend_or_finding") or "")
        metadata["chart_what_it_measures"] = measures
        metadata["chart_axes_or_legend"] = axes
        metadata["chart_main_trend_or_finding"] = finding
        if not degraded:
            content = content.split("\nGrafico (sintesis estructurada):")[0]
            content += (
                "\nGrafico (sintesis estructurada VLM): "
                f"que_mide={measures}; ejes_leyenda={axes}; hallazgo={finding}"
            )
    else:
        description = str(representation.get("description") or "").strip()
        if description and not degraded:
            metadata["visual_description"] = description[:500]
            content += "\nDescripcion VLM: " + description[:500]

    return ManualChunk(
        chunk_id=chunk.chunk_id,
        content=content,
        page=chunk.page,
        section=chunk.section,
        is_visual=chunk.is_visual,
        document_id=chunk.document_id,
        metadata=metadata,
        embedding_text=chunk.embedding_text,
    )


def enrich_visual_representation(
    *,
    llm_engine: _VisionEngine,
    image_path: str,
    visual_kind: VisualKind,
    image_title: str,
    context_window: str,
) -> dict[str, Any]:
    """Return structured representation using VLM, or traceable degradation."""
    prompt = _prompt_for(visual_kind, image_title, context_window)
    try:
        answer = llm_engine.analyze_image(image_path, prompt)
    except UnsupportedVisionModelError:
        return _degraded(visual_kind, "vision_unsupported", image_title=image_title)
    except LLMInferenceError:
        return _degraded(visual_kind, "vlm_unavailable", image_title=image_title)
    except Exception:
        return _degraded(visual_kind, "vlm_error", image_title=image_title)

    text = (answer or "").strip()
    if not text:
        return _degraded(visual_kind, "vlm_empty_response", image_title=image_title)

    if visual_kind == VisualKind.TABLE:
        table = _extract_markdown_table(text)
        if not table:
            return _degraded(visual_kind, "vlm_output_unparseable", image_title=image_title)
        rows = [line for line in table.splitlines() if line.strip().startswith("|")]
        return {
            "representation_type": "table",
            "table_markdown": table,
            "row_count": max(0, len(rows) - 2) if rows else 0,
            "degraded": False,
            "degradation_reason": "",
            "source": "vlm",
        }

    if visual_kind == VisualKind.FORMULA:
        latex, variables = _parse_formula(text)
        if not latex and not variables:
            return _degraded(visual_kind, "vlm_output_unparseable", image_title=image_title)
        return {
            "representation_type": "formula",
            "latex": latex or "",
            "variables": variables,
            "degraded": latex is None,
            "degradation_reason": "formula_not_structured" if latex is None else "",
            "source": "vlm",
        }

    if visual_kind == VisualKind.CHART:
        parsed = _parse_chart(text)
        if not parsed:
            return _degraded(visual_kind, "vlm_output_unparseable", image_title=image_title)
        degraded = any(v == "no_determinado" for v in parsed.values())
        return {
            "representation_type": "chart",
            **parsed,
            "degraded": degraded,
            "degradation_reason": "chart_partially_unresolved" if degraded else "",
            "source": "vlm",
        }

    return {
        "representation_type": visual_kind.value,
        "title_or_caption": image_title,
        "description": text[:500],
        "degraded": False,
        "degradation_reason": "",
        "source": "vlm",
    }
