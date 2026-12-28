"""TDD: SAD-17 Adenda D v2 — per-turn router evidence with selective durable record.

Healthy turns without an explicit contrast mode never persist durable router
evidence (spec §13); degraded turns and contrast turns do.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.router_diagnostics import (
    BREAKER_CLOSED,
    CONTRAST_BASELINE,
    CONTRAST_CHANGED,
    CONTRAST_REJECTED_TIMEOUT_SHIFTED,
    RoleResidencySnapshot,
    RouterBreakerState,
    RouterPhaseLatency,
    RouterTelemetrySnapshot,
    RouterTurnEvidence,
)
from src.domain.services.router_evidence_policy import classify_router_contrast
from src.infrastructure.config.settings import Settings

from .test_orchestrate_agent import StubEmbedding, StubRepository, _settings


class _Recorder:
    def __init__(self) -> None:
        self.events: list[RouterTurnEvidence] = []

    def record(self, evidence: RouterTurnEvidence) -> None:
        self.events.append(evidence)


class _Provider:
    def __init__(self, budget: float = 20.0, *, failures: int = 1) -> None:
        self.budget = budget
        self.failures = failures

    def router_telemetry_snapshot(self) -> RouterTelemetrySnapshot:
        return RouterTelemetrySnapshot(
            latency=RouterPhaseLatency(
                connect_seconds=0.05,
                ttfb_seconds=0.0,
                transport_seconds=self.budget - 0.05,
                total_seconds=self.budget,
                timeout_budget_seconds=self.budget,
                router_prompt_chars=620,
                payload_bytes=2100,
            ),
            breaker=RouterBreakerState(state=BREAKER_CLOSED, consecutive_failures=self.failures),
            residency=RoleResidencySnapshot(text_resident=True, vision_resident=False),
            sequential=True,
            single_tenant=True,
            effective_concurrency=1,
        )


class _TimeoutRouterLLM:
    def __init__(self) -> None:
        self.calls = 0

    def get_orchestrator_decision(self, user_input: str, has_image: bool) -> Any:
        self.calls += 1
        raise LLMInferenceError("router timeout")

    def generate_response(
        self, context: Any, user_input: str, *, attach_images: bool = True
    ) -> str:
        return "Respuesta degradada sin evidencia."

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        return ""

    def consume_call_metrics(self) -> Any:
        from src.domain.models.telemetry import LLMCallMetrics

        return LLMCallMetrics(operation="route", status="timeout", total_seconds=20.0)

    def check_role_availability(self) -> Any:
        from src.domain.models.service_status import (
            LLMServiceStatus,
            RoleAvailability,
            RoleAvailabilityReason,
            ServiceRole,
        )

        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, False, RoleAvailabilityReason.UNAVAILABLE),
        )


class _CleanRouterLLM(_TimeoutRouterLLM):
    def get_orchestrator_decision(self, user_input: str, has_image: bool) -> Any:
        self.calls += 1
        from src.domain.models.agent import OrchestratorDecision

        return OrchestratorDecision(razonamiento="ok", herramienta="buscar_manual")

    def consume_call_metrics(self) -> Any:
        from src.domain.models.telemetry import LLMCallMetrics

        return LLMCallMetrics(operation="route", status="ok", total_seconds=1.0)


def _use_case(
    tmp_path: Path,
    *,
    llm: Any,
    provider: _Provider,
    recorder: _Recorder,
    settings: Settings | None = None,
    contrast_mode: str = "none",
    contrast_configuration_code: str = "none",
    vector_repo: Any | None = None,
) -> OrchestrateAgentUseCase:
    return OrchestrateAgentUseCase(
        llm,
        vector_repo or StubRepository([]),
        StubEmbedding(),
        settings or _settings(tmp_path),
        router_telemetry_provider=provider,
        router_evidence_recorder=recorder,
        contrast_mode=contrast_mode,
        contrast_configuration_code=contrast_configuration_code,
    )


def test_degraded_router_turn_records_complete_objective_package_zero_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    recorder, provider = _Recorder(), _Provider(20.0)
    uc = _use_case(tmp_path, llm=_TimeoutRouterLLM(), provider=provider, recorder=recorder)
    caplog.set_level(logging.INFO)

    secret_query = "consulta confidencial de nitrogeno en planta ALFA-SECRETO-9941"
    result = uc.execute(InboundPayloadDTO(user_input=secret_query))

    assert result.is_degraded is True
    assert result.evidence_state == "unknown_degraded"
    assert result.degradation_code == "router_timeout"
    assert result.degraded_phase == "router"
    assert result.router_evidence is not None
    assert len(recorder.events) == 1
    evidence = recorder.events[0]
    assert evidence.tenant_id == "default"
    assert evidence.latency.timeout_budget_seconds == 20.0
    assert evidence.latency.transport_seconds == pytest.approx(19.95)
    assert evidence.degradation_code == "router_timeout"
    assert evidence.breaker.state == BREAKER_CLOSED
    assert evidence.residency.text_resident is True
    assert evidence.residency.vision_resident is False
    assert evidence.sequential is True
    assert evidence.single_tenant is True
    assert evidence.effective_concurrency == 1
    assert evidence.decision_produced is False
    assert "ROUTER_EVIDENCE | " in caplog.text
    assert "degradation_code=router_timeout" in caplog.text
    assert "ALFA-SECRETO-9941" not in caplog.text
    assert secret_query not in caplog.text


def test_healthy_turn_without_contrast_does_not_persist_durable_evidence(
    tmp_path: Path,
) -> None:
    recorder, provider = _Recorder(), _Provider(20.0)
    uc = _use_case(tmp_path, llm=_CleanRouterLLM(), provider=provider, recorder=recorder)

    result = uc.execute(InboundPayloadDTO(user_input="consulta sana de operacion"))

    assert result.is_degraded is False
    assert result.router_evidence is None
    assert recorder.events == []


def test_healthy_turn_in_contrast_mode_persists_durable_evidence(
    tmp_path: Path,
) -> None:
    recorder, provider = _Recorder(), _Provider(20.0, failures=0)
    uc = _use_case(
        tmp_path,
        llm=_CleanRouterLLM(),
        provider=provider,
        recorder=recorder,
        contrast_mode=CONTRAST_BASELINE,
        contrast_configuration_code="read_timeout_20s",
    )

    result = uc.execute(InboundPayloadDTO(user_input="consulta base"))

    assert result.is_degraded is False
    assert result.router_evidence is not None
    assert len(recorder.events) == 1
    assert recorder.events[0].contrast_mode == CONTRAST_BASELINE
    assert recorder.events[0].decision_produced is True


def test_base_vs_shifted_timeout_contrast_is_rejected_as_non_resolutive(
    tmp_path: Path,
) -> None:
    recorder = _Recorder()
    base = _use_case(
        tmp_path,
        llm=_TimeoutRouterLLM(),
        provider=_Provider(20.0),
        recorder=recorder,
        contrast_mode=CONTRAST_BASELINE,
        contrast_configuration_code="read_timeout_20s",
    )
    base.execute(InboundPayloadDTO(user_input="consulta baseline"))

    changed = _use_case(
        tmp_path,
        llm=_TimeoutRouterLLM(),
        provider=_Provider(40.0, failures=2),
        recorder=recorder,
        contrast_mode=CONTRAST_CHANGED,
        contrast_configuration_code="read_timeout_40s",
    )
    changed.execute(InboundPayloadDTO(user_input="consulta con margen ampliado"))

    assert len(recorder.events) == 2
    assert [e.contrast_mode for e in recorder.events] == [CONTRAST_BASELINE, CONTRAST_CHANGED]
    contrast = classify_router_contrast(recorder.events[0], recorder.events[1])
    assert contrast.outcome == CONTRAST_REJECTED_TIMEOUT_SHIFTED
    assert contrast.accepted is False


@pytest.mark.parametrize(
    ("degradation_code", "expected"),
    [("evidence_absent", "evidence_absent"), ("retrieval_error", "retrieval_error")],
)
def test_router_timeout_stays_separate_from_absence_and_retrieval_failure(
    tmp_path: Path, degradation_code: str, expected: str
) -> None:
    recorder, provider = _Recorder(), _Provider(20.0)
    kwargs: dict[str, Any] = {}
    if degradation_code == "retrieval_error":
        from .test_orchestrate_agent import StubRepository

        class _FailingRepo(StubRepository):
            def search(self, *, query_vector: Any, limit: int, min_score: float = 0.0) -> Any:
                raise RuntimeError("qdrant unavailable")

        kwargs["vector_repo"] = _FailingRepo([])
    uc = _use_case(tmp_path, llm=_CleanRouterLLM(), provider=provider, recorder=recorder, **kwargs)
    result = uc.execute(InboundPayloadDTO(user_input="consulta sin evidencia"))

    assert result.degradation_code == expected
    assert result.degraded_phase != "router"
    assert recorder.events == []
