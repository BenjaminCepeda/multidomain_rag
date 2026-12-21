# Spec anchor: [[spec-contracts-schemas]] §10.8 · [[spec-multimodal-flows]] §8.7
"""Zero-leak service availability contracts.

These models expose only role-level availability for passive UI/status checks.
They must never carry endpoints, model names, filesystem paths, secrets or raw
provider payloads.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class ServiceRole(StrEnum):
    TEXT = "text"
    VISION = "vision"


class RoleAvailabilityReason(StrEnum):
    OK = "ok"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    HTTP_ERROR = "http_error"
    INVALID_RESPONSE = "invalid_response"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class RoleAvailability:
    role: ServiceRole
    available: bool
    reason: RoleAvailabilityReason

    def __post_init__(self) -> None:
        if self.available and self.reason is not RoleAvailabilityReason.OK:
            raise ValueError("available role must use reason ok")
        if not self.available and self.reason is RoleAvailabilityReason.OK:
            raise ValueError("unavailable role cannot use reason ok")


@dataclass(frozen=True, slots=True)
class LLMServiceStatus:
    text: RoleAvailability
    vision: RoleAvailability

    @property
    def all_available(self) -> bool:
        return self.text.available and self.vision.available

    @classmethod
    def unknown(cls) -> LLMServiceStatus:
        return cls(
            text=RoleAvailability(ServiceRole.TEXT, False, RoleAvailabilityReason.UNKNOWN),
            vision=RoleAvailability(ServiceRole.VISION, False, RoleAvailabilityReason.UNKNOWN),
        )
