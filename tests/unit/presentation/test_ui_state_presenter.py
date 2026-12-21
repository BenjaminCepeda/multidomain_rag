"""Unit tests for passive service status presentation."""

from __future__ import annotations

from dataclasses import dataclass

from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.presentation.ui_state_presenter import UIStatePresenter


class FakeEmbedding:
    def model_name(self) -> str:
        return "embed-model"

    def dimension(self) -> int:
        return 1024


class FakeVectorRepo:
    def has_data(self) -> bool:
        return False

    def count(self) -> int:
        return 0


class FakeLLM:
    def __init__(self, status: LLMServiceStatus) -> None:
        self._status = status
        self.calls = 0

    def check_role_availability(self) -> LLMServiceStatus:
        self.calls += 1
        return self._status


@dataclass
class Ctx:
    llm: object
    vector_repo: object
    embedding: object


def test_build_status_reports_text_and_vision_roles_independently() -> None:
    llm = FakeLLM(
        LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, False, RoleAvailabilityReason.UNAVAILABLE),
        )
    )
    presenter = UIStatePresenter(
        Ctx(llm=llm, vector_repo=FakeVectorRepo(), embedding=FakeEmbedding())  # type: ignore[arg-type]
    )

    status = presenter.build_status()

    assert "LM Studio (texto): Disponible" in status
    assert "LM Studio (visión): No disponible" in status
    assert llm.calls == 1
    assert "http" not in status.lower()
    assert "/v1" not in status


def test_build_status_does_not_leak_internal_reason_details() -> None:
    llm = FakeLLM(LLMServiceStatus.unknown())
    presenter = UIStatePresenter(
        Ctx(llm=llm, vector_repo=FakeVectorRepo(), embedding=FakeEmbedding())  # type: ignore[arg-type]
    )

    status = presenter.build_status()

    assert "LM Studio (texto): No disponible" in status
    assert "LM Studio (visión): No disponible" in status
    assert "unknown" not in status.lower()
    assert "trace" not in status.lower()


def test_build_status_reports_qdrant_and_embeddings() -> None:
    class Repo:
        def has_data(self) -> bool:
            return True

        def count(self) -> int:
            return 7

    class Emb:
        def model_name(self) -> str:
            return "bge-m3"

        def dimension(self) -> int:
            return 1024

    llm = FakeLLM(
        LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )
    )
    presenter = UIStatePresenter(Ctx(llm=llm, vector_repo=Repo(), embedding=Emb()))  # type: ignore[arg-type]

    status = presenter.build_status()

    assert "LM Studio (texto): Disponible" in status
    assert "LM Studio (visión): Disponible" in status
    assert "Qdrant: Conectado (7 fragmentos)" in status
    assert "Embeddings: bge-m3 (1024 dims)" in status
