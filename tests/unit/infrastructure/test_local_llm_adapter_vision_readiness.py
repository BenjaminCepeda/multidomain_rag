"""TDD: SAD-18 passive residency/memory gate in the local LLM adapter."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from src.domain.exceptions.core_errors import VisionReadinessError
from src.domain.models.service_status import RoleAvailabilityReason
from src.domain.services.vision_readiness import (
    VISION_MEMORY_BUDGET_EXCEEDED,
    VISION_ROLE_UNAVAILABLE,
)
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.adapters.model_lifecycle import ModelLifecycleManager
from src.infrastructure.config.settings import Settings

from .test_local_llm_adapter import _FakeResponse


class _Session:
    def __init__(self, *, model_ids: tuple[str, ...] = ("test-chat", "test-vision")) -> None:
        self.model_ids = model_ids
        self.get_calls = 0
        self.post_calls: list[dict[str, Any]] = []

    def get(self, url: str, timeout: float) -> SimpleNamespace:
        self.get_calls += 1
        assert url.endswith("/models")
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"data": [{"id": model} for model in self.model_ids]},
        )

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.post_calls.append(json.loads(json.dumps(kwargs["json"])))
        return _FakeResponse()


def _adapter(
    tmp_path: Path,
    *,
    model_ids: tuple[str, ...] = ("test-chat", "test-vision"),
    budget_mb: int = 512,
    lifecycle: ModelLifecycleManager | None = None,
) -> tuple[LocalLLMAdapter, _Session]:
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        extracted_images_path="extracted_images",
        ingest_peak_memory_budget_mb=budget_mb,
    )
    settings.extracted_images_dir.mkdir(parents=True, exist_ok=True)
    session = _Session(model_ids=model_ids)
    adapter = LocalLLMAdapter(
        settings=settings,
        endpoint="http://llm.test/v1",
        model_chat="test-chat",
        model_vision="test-vision",
        timeout=5,
        lifecycle_manager=lifecycle,
    )
    adapter._session = session  # type: ignore[assignment]
    return adapter, session


def _context_with_image(tmp_path: Path) -> list[str]:
    image = tmp_path / "data" / "extracted_images" / "diagram.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    return [
        "=== FRAGMENTO 1 ===\n"
        "FUENTE: manual.pdf\n"
        "PAGINA: 7\n"
        f"IMAGE_PATHS: {image}\n"
        "\n"
        "Cuerpo del fragmento."
    ]


def test_check_vision_readiness_is_passive_and_reports_precheck_time(tmp_path: Path) -> None:
    adapter, session = _adapter(tmp_path)

    readiness = adapter.check_vision_readiness()

    assert readiness.status.vision.available is True
    assert readiness.status.vision.reason is RoleAvailabilityReason.OK
    assert readiness.memory_budget_mb == 512
    assert readiness.estimated_vision_role_mb <= readiness.memory_budget_mb
    assert readiness.precheck_seconds >= 0.0
    assert session.get_calls == 1
    assert session.post_calls == []


def test_generate_response_defers_to_text_when_vision_not_resident(tmp_path: Path) -> None:
    adapter, session = _adapter(tmp_path, model_ids=("test-chat",))
    activations: list[str] = []
    adapter._activate = lambda role, model: activations.append(role) or _noop_context()  # type: ignore[assignment]

    result = adapter.generate_response(_context_with_image(tmp_path), "muestrame el grafico")

    assert result == "respuesta"
    assert activations == ["chat"]
    assert len(session.post_calls) == 1
    payload = session.post_calls[0]
    assert payload["model"] == "test-chat"
    assert isinstance(payload["messages"][1]["content"], str)
    assert "data:image" not in json.dumps(payload)
    metrics = adapter.consume_call_metrics()
    assert metrics is not None
    assert metrics.status == VISION_ROLE_UNAVAILABLE
    assert metrics.images_attached == 0
    assert metrics.images_skipped >= 1
    assert metrics.precheck_seconds >= 0.0
    assert metrics.fallback_seconds >= 0.0


def test_generate_response_blocks_vision_when_memory_budget_exceeded(tmp_path: Path) -> None:
    adapter, session = _adapter(tmp_path, budget_mb=128)
    activations: list[str] = []
    adapter._activate = lambda role, model: activations.append(role) or _noop_context()  # type: ignore[assignment]

    adapter.generate_response(_context_with_image(tmp_path), "muestrame el grafico")

    assert activations == ["chat"]
    assert session.post_calls[0]["model"] == "test-chat"
    metrics = adapter.consume_call_metrics()
    assert metrics is not None
    assert metrics.status == VISION_MEMORY_BUDGET_EXCEEDED
    assert metrics.images_attached == 0


def test_analyze_image_is_blocked_without_resident_role(tmp_path: Path) -> None:
    adapter, session = _adapter(tmp_path, model_ids=("test-chat",))
    activations: list[str] = []
    adapter._activate = lambda role, model: activations.append(role) or _noop_context()  # type: ignore[assignment]
    image = tmp_path / "data" / "extracted_images" / "diagram.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(VisionReadinessError) as exc:
        adapter.analyze_image(str(image))

    assert exc.value.code == VISION_ROLE_UNAVAILABLE
    assert activations == []
    assert session.post_calls == []
    metrics = adapter.consume_call_metrics()
    assert metrics is not None
    assert metrics.status == VISION_ROLE_UNAVAILABLE
    assert metrics.precheck_seconds >= 0.0


def test_analyze_image_proceeds_when_role_resident(tmp_path: Path) -> None:
    adapter, session = _adapter(tmp_path)
    activations: list[str] = []
    adapter._activate = lambda role, model: activations.append(role) or _noop_context()  # type: ignore[assignment]
    image = tmp_path / "data" / "extracted_images" / "diagram.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")

    result = adapter.analyze_image(str(image))

    assert result == "respuesta"
    assert activations == ["vision"]
    assert len(session.post_calls) == 1
    metrics = adapter.consume_call_metrics()
    assert metrics is not None
    assert metrics.status == "ok"
    assert metrics.precheck_seconds >= 0.0


def test_role_switch_required_is_reported_by_passive_readiness(tmp_path: Path) -> None:
    lifecycle = ModelLifecycleManager(Settings(_env_file=None))
    with lifecycle.activate("chat", "test-chat"):
        adapter, _ = _adapter(tmp_path, lifecycle=lifecycle)
        readiness = adapter.check_vision_readiness()

    assert readiness.status.vision.available is True
    assert readiness.role_switch_required is True


def _noop_context():
    from contextlib import nullcontext

    return nullcontext()
