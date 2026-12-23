# Spec anchor: [[spec-contracts-schemas]] · [[spec-phase3-p3c-contention]]
"""Closed contention value objects and dimensional invariants (P3.C).

The visual lane records closed events (pause, exhausted budget, deferred
degradation) with numeric dimensions. No field carries paths, prompts, raw
hashes, payloads or document content.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

CONTENTION_VISUAL_SAMPLE = "visual_sample"
CONTENTION_PAUSE_APPLIED = "pause_applied"
CONTENTION_BUDGET_EXHAUSTED = "budget_exhausted"
CONTENTION_DEFERRED_DEGRADATION = "deferred_degradation"
CONTENTION_KINDS = frozenset(
    {
        CONTENTION_VISUAL_SAMPLE,
        CONTENTION_PAUSE_APPLIED,
        CONTENTION_BUDGET_EXHAUSTED,
        CONTENTION_DEFERRED_DEGRADATION,
    }
)

CONTENTION_REASON_NONE = "none"
CONTENTION_REASON_LATENCY_TREND = "latency_trend_elevated"
CONTENTION_REASON_ABRUPT_DROP = "abrupt_engine_drop"
CONTENTION_REASON_BUDGET_EXHAUSTED = "cooldown_budget_exhausted"
CONTENTION_REASON_VLM_UNAVAILABLE = "vlm_unavailable"
CONTENTION_REASON_VLM_TIMEOUT = "vlm_timeout"
CONTENTION_REASON_VISION_UNSUPPORTED = "vision_unsupported"
CONTENTION_REASON_VLM_ERROR = "vlm_error"
CONTENTION_REASONS = frozenset(
    {
        CONTENTION_REASON_NONE,
        CONTENTION_REASON_LATENCY_TREND,
        CONTENTION_REASON_ABRUPT_DROP,
        CONTENTION_REASON_BUDGET_EXHAUSTED,
        CONTENTION_REASON_VLM_UNAVAILABLE,
        CONTENTION_REASON_VLM_TIMEOUT,
        CONTENTION_REASON_VISION_UNSUPPORTED,
        CONTENTION_REASON_VLM_ERROR,
    }
)
PAUSE_REASONS = frozenset({CONTENTION_REASON_LATENCY_TREND, CONTENTION_REASON_ABRUPT_DROP})
DEGRADATION_REASONS = frozenset(
    {
        CONTENTION_REASON_VLM_UNAVAILABLE,
        CONTENTION_REASON_VLM_TIMEOUT,
        CONTENTION_REASON_VISION_UNSUPPORTED,
        CONTENTION_REASON_VLM_ERROR,
    }
)

CONTENTION_STATE_NOMINAL = "nominal"
CONTENTION_STATE_ELEVATED = "elevated"
CONTENTION_STATE_DEGRADED = "degraded"
CONTENTION_STATE_BUDGET_EXHAUSTED = "budget_exhausted"
CONTENTION_STATES = frozenset(
    {
        CONTENTION_STATE_NOMINAL,
        CONTENTION_STATE_ELEVATED,
        CONTENTION_STATE_DEGRADED,
        CONTENTION_STATE_BUDGET_EXHAUSTED,
    }
)


def _as_int(raw: Mapping[str, object], key: str) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"missing or invalid {key}")
    return value


@dataclass(frozen=True, slots=True)
class VisualSampleDimensions:
    """Numeric dimensions of one visual sample with correlation invariants."""

    image_bytes: int = 0
    image_pixels: int = 0
    payload_bytes: int = 0
    context_chars: int = 0
    output_tokens: int = 0

    def __post_init__(self) -> None:
        if (
            min(
                self.image_bytes,
                self.image_pixels,
                self.payload_bytes,
                self.context_chars,
                self.output_tokens,
            )
            < 0
        ):
            raise ValueError("negative sample dimension")
        if (self.image_bytes == 0) != (self.image_pixels == 0):
            raise ValueError("image bytes and pixels must be null or positive together")
        if self.image_bytes > 0 and self.payload_bytes < self.image_bytes:
            raise ValueError("payload must transport the attached image bytes")

    @property
    def is_empty(self) -> bool:
        return (
            self.image_bytes == 0
            and self.payload_bytes == 0
            and self.context_chars == 0
            and self.output_tokens == 0
        )

    def to_mapping(self) -> dict[str, int]:
        return {
            "image_bytes": self.image_bytes,
            "image_pixels": self.image_pixels,
            "payload_bytes": self.payload_bytes,
            "context_chars": self.context_chars,
            "output_tokens": self.output_tokens,
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> VisualSampleDimensions:
        return cls(
            image_bytes=_as_int(raw, "image_bytes"),
            image_pixels=_as_int(raw, "image_pixels"),
            payload_bytes=_as_int(raw, "payload_bytes"),
            context_chars=_as_int(raw, "context_chars"),
            output_tokens=_as_int(raw, "output_tokens"),
        )


@dataclass(frozen=True, slots=True)
class ContentionEvent:
    """One classified contention sample from the deferred visual lane."""

    kind: str
    reason: str = CONTENTION_REASON_NONE
    duration_ms: float = 0.0
    budget_ms: float = 0.0
    spent_ms: float = 0.0
    latency_ms: float = 0.0
    baseline_ms: float = 0.0
    dimensions: VisualSampleDimensions = field(default_factory=VisualSampleDimensions)

    def __post_init__(self) -> None:
        if self.kind not in CONTENTION_KINDS:
            raise ValueError("unknown contention kind")
        if self.reason not in CONTENTION_REASONS:
            raise ValueError("unknown contention reason")
        if (
            min(self.duration_ms, self.budget_ms, self.spent_ms, self.latency_ms, self.baseline_ms)
            < 0
        ):
            raise ValueError("negative contention measure")
        if self.budget_ms > 0 and self.spent_ms > self.budget_ms:
            raise ValueError("spent budget exceeds total budget")
        if self.kind == CONTENTION_VISUAL_SAMPLE:
            if self.duration_ms != 0:
                raise ValueError("a visual sample never waits")
        elif self.kind == CONTENTION_PAUSE_APPLIED:
            if self.duration_ms <= 0 or self.reason not in PAUSE_REASONS:
                raise ValueError("pause must have positive duration and a pause reason")
            if self.spent_ms < self.duration_ms:
                raise ValueError("pause duration exceeds spent budget")
        elif self.kind == CONTENTION_BUDGET_EXHAUSTED:
            if self.duration_ms != 0 or self.reason != CONTENTION_REASON_BUDGET_EXHAUSTED:
                raise ValueError("exhausted budget never waits")
            if self.budget_ms > 0 and self.spent_ms < self.budget_ms:
                raise ValueError("exhausted budget requires spent >= budget")
        elif self.reason not in DEGRADATION_REASONS:
            raise ValueError("deferred degradation requires a VLM reason")

    @property
    def ratio(self) -> float:
        return self.latency_ms / self.baseline_ms if self.baseline_ms > 0 else 0.0

    def to_mapping(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "reason": self.reason,
            "duration_ms": self.duration_ms,
            "budget_ms": self.budget_ms,
            "spent_ms": self.spent_ms,
            "latency_ms": self.latency_ms,
            "baseline_ms": self.baseline_ms,
            "dimensions": self.dimensions.to_mapping(),
        }

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ContentionEvent:
        kind = raw.get("kind")
        reason = raw.get("reason")
        if not isinstance(kind, str) or not isinstance(reason, str):
            raise ValueError("invalid contention identity")
        dimensions_raw = raw.get("dimensions")
        if not isinstance(dimensions_raw, Mapping):
            raise ValueError("invalid contention dimensions")
        return cls(
            kind=kind,
            reason=reason,
            duration_ms=_as_float(raw, "duration_ms"),
            budget_ms=_as_float(raw, "budget_ms"),
            spent_ms=_as_float(raw, "spent_ms"),
            latency_ms=_as_float(raw, "latency_ms"),
            baseline_ms=_as_float(raw, "baseline_ms"),
            dimensions=VisualSampleDimensions.from_mapping(dimensions_raw),
        )


def _as_float(raw: Mapping[str, object], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"missing or invalid {key}")
    return float(value)


@dataclass(frozen=True, slots=True)
class ContentionSnapshot:
    """Aggregate contention state for one tenant and pass."""

    state: str = CONTENTION_STATE_NOMINAL
    events: int = 0
    pauses_applied: int = 0
    pause_ms: float = 0.0
    budget_exhausted: int = 0
    deferred_degradations: int = 0
    budget_ms: float = 0.0
    spent_ms: float = 0.0
    peak_latency_ms: float = 0.0

    def __post_init__(self) -> None:
        if self.state not in CONTENTION_STATES:
            raise ValueError("unknown contention state")
        if (
            min(
                self.events,
                self.pauses_applied,
                self.budget_exhausted,
                self.deferred_degradations,
            )
            < 0
        ):
            raise ValueError("negative contention counter")
        if min(self.pause_ms, self.budget_ms, self.spent_ms, self.peak_latency_ms) < 0:
            raise ValueError("negative contention total")
        if self.budget_ms > 0 and self.spent_ms > self.budget_ms:
            raise ValueError("spent budget exceeds total budget")
        if self.pause_ms > self.spent_ms:
            raise ValueError("pause total exceeds spent budget")
        if self.pauses_applied + self.budget_exhausted + self.deferred_degradations > self.events:
            raise ValueError("contention counters exceed events")

    @property
    def is_square(self) -> bool:
        return (
            self.pause_ms <= self.spent_ms <= max(self.budget_ms, self.spent_ms)
            and self.pauses_applied + self.budget_exhausted + self.deferred_degradations
            <= self.events
        )
