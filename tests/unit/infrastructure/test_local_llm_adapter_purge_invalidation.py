# Spec anchor: [[spec-phase4-c-visual-role-lifecycle]] §10 · [[spec-phase4-a-ingest-integrity]] §13
"""TDD RED: invalidate transient LLM adapter and visual role state after purge."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from src.domain.services.vision_readiness import (
    VISION_OUTCOME_CONTROLLED_REJECT,
    VISION_ROLE_UNAVAILABLE,
    evaluate_vision_readiness,
)
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.adapters.model_lifecycle import ModelLifecycleManager
from src.infrastructure.config.settings import Settings

from .test_local_llm_adapter import _FakeResponse


class _Session:
    def __init__(self, *, model_ids: tuple[str, ...] = ("test-chat",)) -> None:
        self.model_ids = model_ids
        self.status_code = 200
        self.get_calls = 0
        self.post_calls: list[dict[str, Any]] = []

    def get(self, url: str, timeout: float) -> SimpleNamespace:
        self.get_calls += 1
        assert url.endswith("/models")
        return SimpleNamespace(
            status_code=self.status_code,
            json=lambda: {"data": [{"id": model} for model in self.model_ids]},
        )

    def post(self, url: str, **kwargs: Any) -> _FakeResponse:
        self.post_calls.append(json.loads(json.dumps(kwargs["json"])))
        return _FakeResponse()


def _adapter(tmp_path: Path, lifecycle: ModelLifecycleManager | None = None):
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        extracted_images_path="extracted_images",
        ingest_peak_memory_budget_mb=512,
    )
    settings.extracted_images_dir.mkdir(parents=True, exist_ok=True)
    session = _Session()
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


def test_lifecycle_reset_clears_active_role() -> None:
    lifecycle = ModelLifecycleManager(Settings(_env_file=None))
    with lifecycle.activate("vision", "test-vision"):
        assert lifecycle.active_role == "vision"
    assert lifecycle.active_role == "vision"

    lifecycle.reset()

    assert lifecycle.active_role is None
    assert lifecycle._active_model is None


def test_invalidate_runtime_state_clears_breaker_health_and_role_without_post(
    tmp_path: Path,
) -> None:
    lifecycle = ModelLifecycleManager(Settings(_env_file=None))
    adapter, session = _adapter(tmp_path, lifecycle=lifecycle)
    timeout_before = adapter._vision_timeout
    endpoint_before = adapter._endpoint
    with lifecycle.activate("vision", "test-vision"):
        pass
    adapter._router_breaker.record_failure()
    adapter._router_breaker.record_failure()
    adapter._router_breaker.record_failure()
    assert adapter._router_breaker.snapshot().state == "open"
    assert adapter.check_health() is True
    session.status_code = 503
    assert adapter.check_health() is True  # cached health before invalidation
    adapter._local.passive_checks = 7
    adapter._local.role_switches = 3

    adapter.invalidate_runtime_state("tenant-alpha")

    assert adapter._router_breaker.snapshot().state == "closed"
    assert adapter._router_breaker.snapshot().consecutive_failures == 0
    assert adapter._health_checked_at is None
    assert adapter.check_health() is False  # fresh probe, cache invalidated
    assert lifecycle.active_role is None
    assert getattr(adapter._local, "passive_checks", 0) == 0
    assert getattr(adapter._local, "role_switches", 0) == 0
    assert adapter._vision_timeout == timeout_before
    assert adapter._endpoint == endpoint_before
    assert session.post_calls == []

    # Fresh passive probe: no vision model resident -> controlled rejection stays honest.
    session.status_code = 200
    gets_before = session.get_calls
    readiness = adapter.check_vision_readiness()
    decision = evaluate_vision_readiness(readiness, has_textual_basis=False, lane="query")
    assert decision.ready is False
    assert decision.code == VISION_ROLE_UNAVAILABLE
    assert decision.outcome == VISION_OUTCOME_CONTROLLED_REJECT
    assert session.get_calls == gets_before + 1
    assert session.post_calls == []
