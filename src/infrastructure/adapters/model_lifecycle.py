# Spec anchor: [[spec-architecture-target]] §2.7 · [[spec-contracts-schemas]] §10.1/§10.5
"""In-process model role lifecycle manager.

Enforces mutual exclusion between heavy model roles and performs best-effort
resource release when switching roles. This protects the 32 GB RAM budget in
WSL when LM Studio role switching happens across requests.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

ReleaseHook = Callable[[str], None]


def _default_release_hook(role: str) -> None:
    # Best-effort local resource release; never raises to callers.
    gc.collect()
    try:
        import ctypes

        libc = ctypes.CDLL("libc.so.6")
        malloc_trim = getattr(libc, "malloc_trim", None)
        if malloc_trim is not None:
            malloc_trim(0)
    except Exception:
        # Not available on all platforms; GC already ran.
        logger.debug("MODEL_LIFECYCLE | action=malloc_trim_unavailable")
    logger.info("MODEL_LIFECYCLE | action=release_resources | previous_role=%s", role)


class ModelLifecycleManager:
    """Serialize heavy model roles and release resources on role switches."""

    def __init__(
        self,
        settings: Settings,
        *,
        release_hook: ReleaseHook | None = None,
    ) -> None:
        self._mutual_exclusion = settings.llm_heavy_model_mutual_exclusion
        self._unload_on_switch = settings.llm_model_unload_on_role_switch
        self._release_hook = release_hook or _default_release_hook
        self._lock = threading.RLock()
        self._active_role: str | None = None
        self._active_model: str | None = None

    @property
    def active_role(self) -> str | None:
        with self._lock:
            return self._active_role

    @contextmanager
    def activate(self, role: str, model_name: str) -> Iterator[None]:
        """Activate a model role, enforcing mutual exclusion and release on switch."""
        if not self._mutual_exclusion:
            yield
            return

        started = time.perf_counter()
        with self._lock:
            previous_role = self._active_role
            previous_model = self._active_model
            lock_wait_ms = (time.perf_counter() - started) * 1000.0
            if previous_role and previous_role != role and self._unload_on_switch:
                release_started = time.perf_counter()
                self._release_hook(previous_role)
                release_ms = (time.perf_counter() - release_started) * 1000.0
                logger.info(
                    "MODEL_LIFECYCLE | action=role_switch | from=%s | to=%s | "
                    "from_model=%s | to_model=%s | lock_wait_ms=%.1f | release_ms=%.1f",
                    previous_role,
                    role,
                    previous_model,
                    model_name,
                    lock_wait_ms,
                    release_ms,
                )
            self._active_role = role
            self._active_model = model_name
            try:
                yield
            finally:
                # Keep last active role/model for next switch decision.
                pass

    def reset(self) -> None:
        """Clear active role/model after an external purge (SAD-18 §10)."""
        with self._lock:
            self._active_role = None
            self._active_model = None
