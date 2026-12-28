"""TDD: SAD-17 Adenda D v2 — router phase latency, breaker state and passive residency."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
import requests

from src.domain.exceptions.core_errors import LLMInferenceError
from src.domain.models.router_diagnostics import BREAKER_CLOSED, BREAKER_OPEN
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.config.settings import Settings


def _adapter(**overrides: object) -> LocalLLMAdapter:
    settings = Settings(
        _env_file=None,
        llm_endpoint="http://llm.test/v1",
        llm_model_chat="test-chat",
        llm_model_vision="test-vision",
        llm_router_connect_timeout_seconds=1.5,
        llm_router_read_timeout_seconds=20.0,
        llm_router_failure_threshold=2,
        llm_router_recovery_seconds=60.0,
        **overrides,  # type: ignore[arg-type]
    )
    return LocalLLMAdapter(settings=settings)


def test_router_timeout_snapshot_exposes_phase_latency_and_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter()

    def fake_post(url: str, **kwargs: object) -> object:
        time.sleep(0.02)
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(adapter, "_session", SimpleNamespace(post=fake_post))

    with pytest.raises(LLMInferenceError):
        adapter.get_orchestrator_decision("consulta de prueba", False)

    metrics = adapter.consume_call_metrics()
    assert metrics is not None
    assert metrics.status == "timeout"
    assert metrics.transport_seconds >= 0.015
    assert metrics.total_seconds >= metrics.transport_seconds
    assert metrics.connect_seconds >= 0.0
    assert metrics.ttfb_seconds == 0.0
    assert metrics.role_activation_seconds == 0.0

    snapshot = adapter.router_telemetry_snapshot()
    assert snapshot.latency.timeout_budget_seconds == 20.0
    assert snapshot.latency.transport_seconds >= 0.015
    assert snapshot.latency.total_seconds >= snapshot.latency.transport_seconds
    assert snapshot.breaker.state == BREAKER_CLOSED
    assert snapshot.breaker.consecutive_failures == 1
    assert snapshot.sequential is True
    assert snapshot.single_tenant is True
    assert snapshot.effective_concurrency == 1


def test_breaker_snapshot_distinguishes_open_and_recovery_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter()

    def fake_post(url: str, **kwargs: object) -> object:
        raise requests.exceptions.Timeout("read timed out")

    monkeypatch.setattr(adapter, "_session", SimpleNamespace(post=fake_post))

    for _ in range(2):
        with pytest.raises(LLMInferenceError):
            adapter.get_orchestrator_decision("consulta", False)

    breaker = adapter._router_breaker.snapshot()
    assert breaker.state == BREAKER_OPEN
    assert breaker.consecutive_failures == 2
    assert breaker.recovery_active is True
    assert breaker.recovery_seconds == pytest.approx(60.0, abs=2.0)
    observed = adapter.router_telemetry_snapshot().breaker
    assert observed.state == breaker.state
    assert observed.consecutive_failures == breaker.consecutive_failures
    assert observed.recovery_active == breaker.recovery_active
    assert observed.recovery_seconds == pytest.approx(breaker.recovery_seconds, abs=1.0)


def test_passive_role_residency_snapshot_does_not_switch_or_infer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter()
    switched: list[str] = []
    monkeypatch.setattr(adapter, "_activate", lambda *a, **k: switched.append("x"))
    monkeypatch.setattr(
        adapter._session,
        "get",
        lambda url, timeout: SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": "test-chat"}]},
            raise_for_status=lambda: None,
        ),
    )

    status = adapter.check_role_availability()
    assert status.text.available is True
    assert status.vision.available is False
    assert switched == []

    snapshot = adapter.router_telemetry_snapshot()
    assert snapshot.residency.text_resident is True
    assert snapshot.residency.vision_resident is False
    assert snapshot.residency.passive_checks == 1
    assert snapshot.residency.role_switches == 0
