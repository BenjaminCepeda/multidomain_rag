# Spec anchor: [[spec-contracts-schemas]] §10.11 · [[spec-multimodal-flows]] §8.10
"""Pure, tenant-partitioned adaptive cooldown based on effective inference latency.

Only effective (non-degraded) VLM inferences feed the moving average; cache reuse
and degraded outcomes are excluded. A bounded wait is decided from the observed
increase over the previous moving average and applied before the next effective
inference. This service never aborts: sustained unavailability remains owned by
VisualEnrichmentGuard with batch scope.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock

COOLDOWN_REASON_LATENCY_TREND = "latency_trend_elevated"
COOLDOWN_BUDGET_EXHAUSTED = "cooldown_budget_exhausted"
COOLDOWN_REASONS = frozenset({COOLDOWN_REASON_LATENCY_TREND, COOLDOWN_BUDGET_EXHAUSTED})

DEFAULT_WINDOW_SIZE = 5
DEFAULT_RATIO = 1.5
DEFAULT_MIN_INCREASE_MS = 250.0
DEFAULT_BASE_COOLDOWN_MS = 500.0
DEFAULT_MAX_COOLDOWN_MS = 2000.0
DEFAULT_BUDGET_MS = 10000.0


@dataclass(frozen=True, slots=True)
class CooldownDecision:
    """Bounded cooldown decision derived from one effective inference."""

    reason: str | None
    duration_ms: float
    baseline_ms: float
    observed_ms: float
    increase_ratio: float


class VisualEnrichmentPacer:
    """Thread-safe, tenant-partitioned moving average and bounded cooldown state."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        window_size: int = DEFAULT_WINDOW_SIZE,
        ratio: float = DEFAULT_RATIO,
        min_increase_ms: float = DEFAULT_MIN_INCREASE_MS,
        base_cooldown_ms: float = DEFAULT_BASE_COOLDOWN_MS,
        max_cooldown_ms: float = DEFAULT_MAX_COOLDOWN_MS,
        budget_ms: float = DEFAULT_BUDGET_MS,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        if window_size < 2:
            raise ValueError("window_size must be >= 2")
        if ratio <= 1.0:
            raise ValueError("ratio must be > 1.0")
        if min_increase_ms < 0 or base_cooldown_ms < 0 or max_cooldown_ms < base_cooldown_ms:
            raise ValueError("invalid cooldown latency bounds")
        if budget_ms < 0:
            raise ValueError("budget_ms must be >= 0")
        self._enabled = enabled
        self._window_size = window_size
        self._ratio = ratio
        self._min_increase_ms = min_increase_ms
        self._base_cooldown_ms = base_cooldown_ms
        self._max_cooldown_ms = max_cooldown_ms
        self._budget_ms = budget_ms
        self._sleeper = sleeper if sleeper is not None else time.sleep
        self._samples: dict[str, deque[float]] = {}
        self._pending: dict[str, CooldownDecision] = {}
        self._spent: dict[str, float] = {}
        self._lock = Lock()

    def start_batch(self, tenant_id: str) -> None:
        """Reset the per-batch cooldown budget without clearing the tenant average."""
        with self._lock:
            self._pending.pop(tenant_id, None)
            self._spent[tenant_id] = 0.0

    def record_effective_inference(self, tenant_id: str, latency_ms: float) -> CooldownDecision:
        """Record one non-degraded VLM inference and compute the next bounded wait."""
        with self._lock:
            samples = self._samples.setdefault(tenant_id, deque(maxlen=self._window_size))
            baseline = sum(samples) / len(samples) if samples else 0.0
            samples.append(latency_ms)
            increase = latency_ms - baseline
            ratio = latency_ms / baseline if baseline > 0 else 0.0
            elevated = (
                self._enabled
                and len(samples) >= 3
                and baseline > 0
                and increase >= self._min_increase_ms
                and ratio >= self._ratio
            )
            duration = (
                min(self._max_cooldown_ms, self._base_cooldown_ms * min(2.0, ratio))
                if elevated
                else 0.0
            )
            decision = CooldownDecision(
                reason=COOLDOWN_REASON_LATENCY_TREND if elevated else None,
                duration_ms=duration,
                baseline_ms=baseline,
                observed_ms=latency_ms,
                increase_ratio=ratio,
            )
            if elevated:
                self._pending[tenant_id] = decision
            return decision

    def acquire(self, tenant_id: str) -> tuple[str | None, float]:
        """Consume the pending cooldown, sleep within budget, return (reason, ms)."""
        with self._lock:
            decision = self._pending.pop(tenant_id, None)
            if decision is None or decision.duration_ms <= 0:
                return None, 0.0
            remaining = max(0.0, self._budget_ms - self._spent.get(tenant_id, 0.0))
            if remaining <= 0:
                return COOLDOWN_BUDGET_EXHAUSTED, 0.0
            duration = min(decision.duration_ms, remaining)
            self._spent[tenant_id] = self._spent.get(tenant_id, 0.0) + duration
        self._sleeper(duration / 1000.0)
        return decision.reason, duration

    def moving_average(self, tenant_id: str) -> float | None:
        """Return the tenant's current moving average of effective inferences."""
        with self._lock:
            samples = self._samples.get(tenant_id)
            if not samples:
                return None
            return sum(samples) / len(samples)
