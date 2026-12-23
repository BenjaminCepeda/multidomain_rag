"""TDD: P3.B standard QA stays text-only and propagates visual coverage."""

from __future__ import annotations

from pathlib import Path

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.domain.models.visual_coverage import VISUAL_STATE_CONSOLIDATED
from src.domain.services.visual_coverage import with_visual_state

from .test_orchestrate_agent import (
    StubLLM,
    _settings,
    _text_chunk,
    _use_case,
    _visual_chunk,
)


def test_standard_qa_never_invokes_vision_and_reports_partial_coverage(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    llm = StubLLM()
    image = settings.extracted_images_dir / "diagram.png"
    use_case = _use_case(settings, [_visual_chunk(str(image))], llm=llm)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.used_tool == "buscar_manual"
    assert llm.analyzed_images == []
    assert result.visual_coverage == "partial"
    assert result.pending_visual_chunks == 1
    assert any("COBERTURA_VISUAL: pending" in fragment for fragment in llm.last_context)


def test_consolidated_visual_reports_complete_coverage(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    llm = StubLLM()
    image = settings.extracted_images_dir / "diagram.png"
    chunk = with_visual_state(_visual_chunk(str(image)), VISUAL_STATE_CONSOLIDATED)
    use_case = _use_case(settings, [chunk], llm=llm)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.visual_coverage == "complete"
    assert result.pending_visual_chunks == 0
    assert not any("COBERTURA_VISUAL" in fragment for fragment in llm.last_context)
    assert llm.analyzed_images == []


def test_text_only_context_reports_not_applicable(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    llm = StubLLM()
    use_case = _use_case(settings, [_text_chunk("/tmp/unused.png")], llm=llm)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.visual_coverage == "not_applicable"
    assert result.pending_visual_chunks == 0
    assert llm.analyzed_images == []
