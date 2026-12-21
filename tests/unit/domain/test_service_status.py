"""Contract tests for zero-leak role availability models."""

from __future__ import annotations

import pytest

from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)


def test_role_availability_rejects_inconsistent_ok_state() -> None:
    with pytest.raises(ValueError):
        RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.UNAVAILABLE)
    with pytest.raises(ValueError):
        RoleAvailability(ServiceRole.VISION, False, RoleAvailabilityReason.OK)


def test_llm_service_status_reports_all_available() -> None:
    status = LLMServiceStatus(
        text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
        vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
    )

    assert status.all_available is True


def test_llm_service_status_unknown_is_closed_and_unavailable() -> None:
    status = LLMServiceStatus.unknown()

    assert status.text.available is False
    assert status.vision.available is False
    assert status.text.reason is RoleAvailabilityReason.UNKNOWN
    assert status.vision.reason is RoleAvailabilityReason.UNKNOWN
    assert status.all_available is False
