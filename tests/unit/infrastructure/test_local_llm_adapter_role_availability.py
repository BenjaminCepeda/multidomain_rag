"""Passive role availability checks (no inference, no role switch)."""

from __future__ import annotations

from types import SimpleNamespace

import requests

from src.domain.models.service_status import RoleAvailabilityReason
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.config.settings import Settings


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        llm_endpoint="http://localhost:1234/v1",
        llm_model_chat="qwen3-14b",
        llm_model_vision="qwen2.5-vl-7b-instruct",
    )


def test_role_availability_reports_both_roles_independently(monkeypatch) -> None:
    adapter = LocalLLMAdapter(_settings())
    calls = {"count": 0}

    def fake_get(url: str, timeout: int):
        calls["count"] += 1
        assert url.endswith("/models")
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": "qwen3-14b"}]},
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr(adapter._session, "get", fake_get)

    status = adapter.check_role_availability()

    assert status.text.available is True
    assert status.text.reason is RoleAvailabilityReason.OK
    assert status.vision.available is False
    assert status.vision.reason is RoleAvailabilityReason.UNAVAILABLE
    assert calls["count"] == 1


def test_role_availability_handles_timeout_without_leaking_details(monkeypatch) -> None:
    adapter = LocalLLMAdapter(_settings())

    def fake_get(url: str, timeout: int):
        raise requests.exceptions.Timeout("http://secret/internal")

    monkeypatch.setattr(adapter._session, "get", fake_get)

    status = adapter.check_role_availability()

    assert status.text.available is False
    assert status.vision.available is False
    assert status.text.reason is RoleAvailabilityReason.TIMEOUT
    assert status.vision.reason is RoleAvailabilityReason.TIMEOUT


def test_role_availability_does_not_switch_roles(monkeypatch) -> None:
    adapter = LocalLLMAdapter(_settings())
    switched: list[str] = []
    monkeypatch.setattr(adapter, "_activate", lambda *a, **k: switched.append("x"))

    monkeypatch.setattr(
        adapter._session,
        "get",
        lambda url, timeout: SimpleNamespace(status_code=200, json=lambda: {"data": []}),
    )

    adapter.check_role_availability()

    assert switched == []
