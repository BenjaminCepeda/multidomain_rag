"""Unit tests for VLM visual enrichment with traceable degradation (SAD-03 §10.4)."""

from __future__ import annotations

from src.domain.exceptions.core_errors import LLMInferenceError, UnsupportedVisionModelError
from src.domain.models.visual import VisualKind
from src.domain.services.visual_enrichment import enrich_visual_representation


class FakeVisionLLM:
    def __init__(self, answer: str = "") -> None:
        self.answer = answer
        self.calls: list[tuple[str, str | None]] = []

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        self.calls.append((image_path, question))
        return self.answer


class FailingVisionLLM:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        raise self.exc


def test_table_enrichment_parses_markdown_table() -> None:
    llm = FakeVisionLLM(answer="| Param | Valor |\n| --- | --- |\n| V | 5V |\n| I | 1A |")
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.TABLE,
        image_title="Tabla 1",
        context_window="Parametros electricos",
    )

    assert rep["representation_type"] == "table"
    assert rep["degraded"] is False
    assert "| I | 1A |" in str(rep["table_markdown"])
    assert rep["source"] == "vlm"
    assert llm.calls


def test_formula_enrichment_parses_latex_and_variables() -> None:
    llm = FakeVisionLLM(
        answer=(
            "LATEX: V = I * R\nVARIABLES:\n"
            "- V: voltaje [V]\n- I: corriente [A]\n- R: resistencia [Ohm]"
        )
    )
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.FORMULA,
        image_title="Ecuacion 1",
        context_window="Ley de Ohm",
    )

    assert rep["representation_type"] == "formula"
    assert "V = I * R" in str(rep["latex"])
    names = {v["name"] for v in rep["variables"]}  # type: ignore[index]
    assert {"V", "I", "R"}.issubset(names)
    assert rep["degraded"] is False


def test_chart_enrichment_returns_structured_synthesis() -> None:
    llm = FakeVisionLLM(
        answer=(
            "QUE_MIDE: Temperatura vs tiempo\n"
            "EJES_O_LEYENDA: X=tiempo (s), Y=temperatura (C)\n"
            "HALLAZGO: tendencia ascendente"
        )
    )
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.CHART,
        image_title="Grafico 1",
        context_window="Sensor termico",
    )

    assert rep["representation_type"] == "chart"
    assert "Temperatura" in str(rep["what_it_measures"])
    assert "ascendente" in str(rep["main_trend_or_finding"])
    assert rep["degraded"] is False


def test_enrichment_degrades_when_vlm_unavailable() -> None:
    llm = FailingVisionLLM(LLMInferenceError("down"))
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.TABLE,
        image_title="Tabla 1",
        context_window="ctx",
    )

    assert rep["degraded"] is True
    assert rep["degradation_reason"] == "vlm_unavailable"
    assert rep["source"] == "vlm"


def test_enrichment_degrades_when_vision_unsupported() -> None:
    llm = FailingVisionLLM(UnsupportedVisionModelError("no vision"))
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.FORMULA,
        image_title="Eq",
        context_window="ctx",
    )

    assert rep["degraded"] is True
    assert rep["degradation_reason"] == "vision_unsupported"


def test_enrichment_degrades_on_unparseable_output() -> None:
    llm = FakeVisionLLM(answer="no entiendo la imagen")
    rep = enrich_visual_representation(
        llm_engine=llm,  # type: ignore[arg-type]
        image_path="/tmp/img.png",
        visual_kind=VisualKind.TABLE,
        image_title="Tabla",
        context_window="ctx",
    )

    assert rep["degraded"] is True
    assert rep["degradation_reason"] == "vlm_output_unparseable"


def test_apply_visual_enrichment_updates_metadata_and_content() -> None:
    from src.domain.models.document import ManualChunk
    from src.domain.models.ids import ChunkId
    from src.domain.services.visual_enrichment import apply_visual_enrichment

    chunk = ManualChunk(
        chunk_id=ChunkId(value="doc:root:1:0"),
        content="Tabla 1\nContexto: datos",
        page=1,
        is_visual=True,
        metadata={
            "visual_kind": "table",
            "visual_representation_type": "table",
            "visual_degraded": True,
            "degradation_reason": "table_structure_unavailable",
            "table_markdown": "",
            "image_path": "/tmp/img.png",
        },
    )
    rep = {
        "representation_type": "table",
        "table_markdown": "| A | B |\n| --- | --- |\n| 1 | 2 |",
        "row_count": 1,
        "degraded": False,
        "degradation_reason": "",
        "source": "vlm",
    }

    enriched = apply_visual_enrichment(chunk, rep)

    assert enriched is not chunk
    assert enriched.metadata["visual_degraded"] is False
    assert enriched.metadata["degradation_reason"] == ""
    assert enriched.metadata["visual_representation_source"] == "vlm"
    assert enriched.metadata["visual_enrichment_policy_version"] == "1.1.0"
    assert "| 1 | 2 |" in enriched.metadata["table_markdown"]
    assert "Tabla (estructura VLM)" in enriched.content
