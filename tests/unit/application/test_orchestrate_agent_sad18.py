"""TDD: SAD-18 passive vision gate in the QA orchestration use case."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.domain.services.vision_readiness import (
    VISION_MEMORY_BUDGET_EXCEEDED,
    VISION_OUTCOME_CONTROLLED_REJECT,
    VISION_OUTCOME_DEFER,
    VISION_OUTCOME_TRACEABLE_DEGRADATION,
    VISION_ROLE_UNAVAILABLE,
    VisionReadiness,
)

from .test_orchestrate_agent import (
    StubEmbedding,
    StubLLM,
    StubRepository,
    _settings,
    _text_chunk,
    _visual_chunk,
)


class ReadinessProvider:
    def __init__(self, readiness: VisionReadiness) -> None:
        self.readiness = readiness
        self.calls = 0

    def check_vision_readiness(self) -> VisionReadiness:
        self.calls += 1
        return self.readiness


def _status(*, vision: bool = True) -> LLMServiceStatus:
    return LLMServiceStatus(
        text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
        vision=RoleAvailability(
            ServiceRole.VISION,
            vision,
            RoleAvailabilityReason.OK if vision else RoleAvailabilityReason.UNAVAILABLE,
        ),
    )


def _readiness(**overrides: object) -> VisionReadiness:
    base = dict(
        status=_status(),
        memory_budget_mb=512,
        estimated_vision_role_mb=512,
        precheck_seconds=0.02,
    )
    base.update(overrides)
    return VisionReadiness(**base)  # type: ignore[arg-type]


def _visual_evidence_chunk(tmp_path: Path):
    settings = _settings(tmp_path)
    settings.extracted_images_dir.mkdir(parents=True, exist_ok=True)
    asset = settings.extracted_images_dir / "diagram.png"
    asset.write_bytes(b"\x89PNG\r\n\x1a\n")
    chunk = _visual_chunk("diagram.png")
    chunk.metadata["vision_paths"] = "diagram.png"
    return chunk


def _case(tmp_path: Path, provider: ReadinessProvider, llm: StubLLM):
    repo = StubRepository([_visual_evidence_chunk(tmp_path), _text_chunk("")])
    return OrchestrateAgentUseCase(
        llm,
        repo,
        StubEmbedding(),
        _settings(tmp_path),
        readiness_provider=provider,
    )


def test_vision_unavailable_defers_to_text_without_attaching_images(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    llm = StubLLM()
    provider = ReadinessProvider(_readiness(status=_status(vision=False)))
    uc = _case(tmp_path, provider, llm)
    caplog.set_level(logging.INFO)

    result = uc.execute(InboundPayloadDTO(user_input="muestra el diagrama de flujo"))

    assert provider.calls == 1
    assert llm.last_attach_images is False
    assert "IMAGE_PATHS:" not in "\n".join(llm.last_context)
    assert result.is_degraded is True
    assert result.degradation_code == VISION_ROLE_UNAVAILABLE
    assert result.degraded_phase == "vision"
    assert result.vision_outcome == VISION_OUTCOME_DEFER
    assert result.evidence_state == "present"
    assert result.timings is not None
    assert result.timings.precheck_seconds == 0.02
    assert "VISION_PRECHECK" in caplog.text
    assert "code=vision_role_unavailable" in caplog.text
    assert "vision_outcome=defer" in caplog.text


def test_controlled_reject_when_vision_unavailable_without_textual_basis(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    llm = StubLLM()
    provider = ReadinessProvider(_readiness(status=_status(vision=False)))
    uc = OrchestrateAgentUseCase(
        llm,
        StubRepository([_visual_evidence_chunk(tmp_path)]),
        StubEmbedding(),
        _settings(tmp_path),
        readiness_provider=provider,
    )
    caplog.set_level(logging.INFO)

    result = uc.execute(InboundPayloadDTO(user_input="muestra el diagrama de flujo"))

    assert provider.calls == 1
    assert llm.last_context == []
    assert result.is_degraded is True
    assert result.degradation_code == VISION_ROLE_UNAVAILABLE
    assert result.degraded_phase == "vision"
    assert result.vision_outcome == VISION_OUTCOME_CONTROLLED_REJECT
    assert result.evidence_state == "unknown_degraded"
    assert "codigo: vision_role_unavailable" in result.response_text
    assert "vision_outcome=controlled_reject" in caplog.text


def test_memory_budget_exceeded_produces_traceable_degradation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    llm = StubLLM()
    provider = ReadinessProvider(_readiness(memory_budget_mb=128))
    uc = _case(tmp_path, provider, llm)
    caplog.set_level(logging.INFO)

    result = uc.execute(InboundPayloadDTO(user_input="muestra el diagrama de flujo"))

    assert llm.last_context == []
    assert result.degradation_code == VISION_MEMORY_BUDGET_EXCEEDED
    assert result.vision_outcome == VISION_OUTCOME_TRACEABLE_DEGRADATION
    assert result.degraded_phase == "vision"
    assert "vision_memory_budget_exceeded" in result.response_text
    assert "vision_outcome=traceable_degradation" in caplog.text


def test_resident_vision_keeps_attachment_enabled(tmp_path: Path) -> None:
    llm = StubLLM()
    provider = ReadinessProvider(_readiness())
    uc = _case(tmp_path, provider, llm)

    result = uc.execute(InboundPayloadDTO(user_input="muestra el diagrama de flujo"))

    assert provider.calls == 1
    assert llm.last_attach_images is True
    assert result.is_degraded is False
    assert result.vision_outcome == "none"
