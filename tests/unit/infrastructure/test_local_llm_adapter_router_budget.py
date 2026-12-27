"""TDD: SAD-17 Adenda C — env-governed router budgets injected into the LLM adapter."""

from __future__ import annotations

import json
from typing import Any

import pytest
import requests

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.ports.vector_repository import IVectorRepository
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.config.settings import Settings

from ..application.test_orchestrate_agent import StubEmbedding, StubRepository


class _FakeResponse:
    def __init__(self, content: str, status_code: int = 200) -> None:
        self._content = content
        self.status_code = status_code
        self.text = json.dumps({"choices": [{"message": {"content": content}}]})

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError("http_error", response=self)  # type: ignore[arg-type]

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": self._content}}]}


def _configured_adapter(**overrides: object) -> tuple[LocalLLMAdapter, Settings]:
    settings = Settings(
        _env_file=None,
        llm_endpoint="http://llm.test/v1",
        llm_model_chat="test-chat",
        llm_model_vision="test-vision",
        **overrides,  # type: ignore[arg-type]
    )
    return LocalLLMAdapter(settings=settings), settings


def test_adapter_applies_env_governed_router_budget_and_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, settings = _configured_adapter(
        llm_router_connect_timeout_seconds=2.5,
        llm_router_read_timeout_seconds=25.0,
        llm_router_max_tokens=40,
        llm_router_failure_threshold=5,
        llm_router_recovery_seconds=45.0,
        llm_generation_read_timeout_seconds=300.0,
    )
    captured: dict[str, Any] = {}

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        captured.update(kwargs)
        return _FakeResponse('{"herramienta": "buscar_manual"}')

    monkeypatch.setattr(adapter, "_session", type("S", (), {"post": staticmethod(fake_post)})())

    decision = adapter.get_orchestrator_decision("consulta tecnica", False)

    assert decision.herramienta == "buscar_manual"
    assert captured["timeout"] == settings.effective_router_timeout_seconds == (2.5, 25.0)
    assert captured["json"]["max_tokens"] == 40
    assert adapter._router_breaker._failure_threshold == 5
    assert adapter._router_breaker._recovery_seconds == 45.0


def test_env_configured_router_timeout_is_distinct_from_evidence_absent_and_retrieval_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, _ = _configured_adapter(
        llm_router_connect_timeout_seconds=1.0,
        llm_router_read_timeout_seconds=5.0,
    )

    def fake_post(url: str, **kwargs: Any) -> _FakeResponse:
        raise requests.Timeout("read timeout")

    monkeypatch.setattr(adapter, "_session", type("S", (), {"post": staticmethod(fake_post)})())
    settings = Settings(
        _env_file=None,
        llm_router_connect_timeout_seconds=1.0,
        llm_router_read_timeout_seconds=5.0,
    )
    uc_router = OrchestrateAgentUseCase(adapter, StubRepository([]), StubEmbedding(), settings)
    payload = InboundPayloadDTO(user_input="¿Qué dice el manual sobre nitrogeno?")
    router_dto = uc_router.execute(payload)

    class _AbsentLLM:
        def get_orchestrator_decision(self, user_input: str, has_image: bool) -> Any:
            from src.domain.models.agent import OrchestratorDecision

            return OrchestratorDecision(razonamiento="ok", herramienta="buscar_manual")

        def generate_response(
            self, context: Any, user_input: str, *, attach_images: bool = True
        ) -> str:
            return "sin evidencia"

        def consume_call_metrics(self) -> Any:
            return None

        def check_role_availability(self) -> Any:
            from src.domain.models.service_status import (
                LLMServiceStatus,
                RoleAvailability,
                RoleAvailabilityReason,
                ServiceRole,
            )

            return LLMServiceStatus(
                text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
                vision=RoleAvailability(
                    ServiceRole.VISION, False, RoleAvailabilityReason.UNAVAILABLE
                ),
            )

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            return ""

    uc_absent = OrchestrateAgentUseCase(_AbsentLLM(), StubRepository([]), StubEmbedding(), settings)
    absent_dto = uc_absent.execute(
        InboundPayloadDTO(user_input="¿Qué dice el manual sobre nitrogeno?")
    )

    class _FailingRepo(IVectorRepository):
        def ensure_collection(self, vector_dim: int) -> None:
            return None

        def upsert(self, chunks: Any, vectors: Any) -> None:
            return None

        def search(self, query_vector: Any, limit: int, min_score: float) -> Any:
            raise RuntimeError("qdrant down")

        def count(self) -> int:
            return 0

        def exists_by_id(self, chunk_id: str) -> bool:
            return False

        def exists_by_file_hash(self, file_hash: str) -> bool:
            return False

        def clear(self) -> None:
            return None

        def delete_by_source(self, source: str) -> None:
            return None

        def list_sources(self) -> list[str]:
            return []

        def delete_by_chunk_ids(self, chunk_ids: Any) -> int:
            return 0

    uc_retrieval = OrchestrateAgentUseCase(_AbsentLLM(), _FailingRepo(), StubEmbedding(), settings)
    retrieval_dto = uc_retrieval.execute(
        InboundPayloadDTO(user_input="¿Qué dice el manual sobre nitrogeno?")
    )

    assert router_dto.evidence_state == "unknown_degraded"
    assert router_dto.degradation_code == "router_timeout"
    assert router_dto.degraded_phase == "router"
    assert router_dto.is_degraded is True
    assert absent_dto.evidence_state == "absent"
    assert absent_dto.degradation_code == "evidence_absent"
    assert absent_dto.is_degraded is False
    assert retrieval_dto.evidence_state == "unknown_degraded"
    assert retrieval_dto.degradation_code == "retrieval_error"
    assert retrieval_dto.degraded_phase == "retrieval"
    assert (
        len({router_dto.response_text, absent_dto.response_text, retrieval_dto.response_text}) == 3
    )
