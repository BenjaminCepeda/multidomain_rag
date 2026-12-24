"""TDD: SAD-17 exempt intents and orthogonal failure attribution in QA."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.embedding import EmbeddingVector
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.vector_repository import IVectorRepository

from .test_orchestrate_agent import (
    FailingRouterLLM,
    StubEmbedding,
    StubLLM,
    StubRepository,
    TimeoutRouterLLM,
    _settings,
    _text_chunk,
    _use_case,
)


class GuardedEmbedding(IEmbeddingService):
    def __init__(self) -> None:
        self.calls = 0

    def embed_text(self, text: str) -> EmbeddingVector:
        self.calls += 1
        raise AssertionError("exempt intent must not embed")

    def embed_batch(self, texts, batch_size=None):
        self.calls += 1
        raise AssertionError("exempt intent must not embed")

    def dimension(self) -> int:
        return 2

    def model_name(self) -> str:
        return "guarded"


class GuardedRepository(IVectorRepository):
    def __init__(self) -> None:
        self.calls = 0

    def ensure_collection(self, vector_dim: int) -> None:
        return None

    def upsert(self, chunks, vectors) -> None:
        return None

    def search(self, *, query_vector, limit, min_score=0.0):
        self.calls += 1
        raise AssertionError("exempt intent must not retrieve")

    def exists_by_id(self, chunk_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        return False

    def clear(self) -> None:
        return None

    def list_sources(self) -> list[str]:
        return []

    def delete_by_source(self, source: str) -> None:
        return None

    def count(self) -> int:
        return 0


class GuardedLLM(FailingRouterLLM):
    def __init__(self) -> None:
        self.router_calls = 0
        self.generation_calls = 0
        self.vision_calls = 0

    def get_orchestrator_decision(self, user_input: str, has_image: bool):
        self.router_calls += 1
        raise AssertionError("exempt intent must not call the router")

    def generate_response(self, context, user_input, *, attach_images: bool = True) -> str:
        self.generation_calls += 1
        raise AssertionError("exempt intent must not call generation")

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        self.vision_calls += 1
        raise AssertionError("exempt intent must not call vision")


@pytest.mark.parametrize(
    ("query", "category"),
    [
        ("hola", "meta"),
        ("esta disponible el servicio", "availability"),
        ("que formatos admite el sistema", "capabilities"),
    ],
)
def test_exempt_intents_skip_router_retrieval_and_generation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, query: str, category: str
) -> None:
    llm, embedding, repo = GuardedLLM(), GuardedEmbedding(), GuardedRepository()
    use_case = OrchestrateAgentUseCase(llm, repo, embedding, _settings(tmp_path))
    caplog.set_level(logging.INFO)

    result = use_case.execute(InboundPayloadDTO(user_input=query))

    assert (llm.router_calls, llm.generation_calls, llm.vision_calls) == (0, 0, 0)
    assert (embedding.calls, repo.calls) == (0, 0)
    assert result.used_tool == "responder_directo"
    assert result.is_degraded is False
    assert result.evidence_state == "not_applicable"
    assert result.degradation_code is None
    assert result.degraded_phase == "none"
    assert result.exempt_category == category
    assert result.response_text
    assert query not in caplog.text
    assert "TURN_TRACE" in caplog.text
    assert f"exempt_category={category}" in caplog.text
    assert "evidence_state=not_applicable" in caplog.text


def test_evidence_absent_is_not_reported_as_degradation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_case = _use_case(_settings(tmp_path), [], llm=StubLLM(), embedding=StubEmbedding())
    caplog.set_level(logging.INFO)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.is_degraded is False
    assert result.evidence_state == "absent"
    assert result.degradation_code == "evidence_absent"
    assert result.degraded_phase == "none"
    assert result.error_log is None
    assert "No hay informacion relevante" in result.response_text
    assert "evidence_state=absent" in caplog.text
    assert "degradation_code=evidence_absent" in caplog.text


def test_router_timeout_without_evidence_is_not_disguised_as_evidence_absent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    llm = TimeoutRouterLLM()
    use_case = _use_case(_settings(tmp_path), [], llm=llm)
    caplog.set_level(logging.INFO)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.is_degraded is True
    assert result.evidence_state == "unknown_degraded"
    assert result.degradation_code == "router_timeout"
    assert result.degraded_phase == "router"
    assert result.error_log == "router_timeout"
    assert llm.last_context == []
    assert "No hay informacion relevante" not in result.response_text
    assert "enrutador" in result.response_text.lower()
    assert "degraded_phase=router" in caplog.text
    assert "evidence_state=unknown_degraded" in caplog.text


def test_retrieval_error_is_distinct_from_evidence_absent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class FailingRepo(StubRepository):
        def search(self, *, query_vector, limit, min_score=0.0):
            raise LLMInferenceError("retrieval transport broken")

    use_case = _use_case(_settings(tmp_path), [], embedding=StubEmbedding())
    use_case._repo = FailingRepo([])
    caplog.set_level(logging.INFO)

    result = use_case.execute(InboundPayloadDTO(user_input="explica el proceso"))

    assert result.is_degraded is True
    assert result.evidence_state == "unknown_degraded"
    assert result.degraded_phase == "retrieval"
    assert result.degradation_code == "retrieval_error"
    assert "No hay informacion relevante" not in result.response_text
    assert "Aviso del sistema" in result.response_text
    assert "degraded_phase=retrieval" in caplog.text


def test_visual_intent_keeps_priority_over_exempt_category(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_case = _use_case(
        _settings(tmp_path),
        [_text_chunk(""), _text_chunk("")],
        llm=FailingRouterLLM(),
    )
    caplog.set_level(logging.INFO)

    result = use_case.execute(
        InboundPayloadDTO(user_input="muestra el diagrama de disponibilidad del servicio")
    )

    assert result.exempt_category == "none"
    assert "forced_tool=analizar_imagen" in caplog.text
    assert result.is_degraded is True
    assert result.degraded_phase == "router"
