"""Unit tests for model lifecycle mutual exclusion (SAD-02 §2.7, SAD-03 §10.5)."""

from __future__ import annotations

import threading
import time

from src.infrastructure.adapters.model_lifecycle import ModelLifecycleManager
from src.infrastructure.config.settings import Settings


def test_mutual_exclusion_serializes_role_activation() -> None:
    settings = Settings(_env_file=None, llm_heavy_model_mutual_exclusion=True)
    manager = ModelLifecycleManager(settings)
    events: list[tuple[str, str]] = []
    lock = threading.Lock()

    def worker(role: str) -> None:
        with manager.activate(role, f"model-{role}"):
            with lock:
                events.append(("enter", role))
            time.sleep(0.05)
            with lock:
                events.append(("exit", role))

    t1 = threading.Thread(target=worker, args=("chat",))
    t2 = threading.Thread(target=worker, args=("vision",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # No interleaving: one role must exit before the other enters.
    assert events[0][0] == "enter"
    assert events[1][0] == "exit"
    assert events[2][0] == "enter"
    assert events[3][0] == "exit"


def test_role_switch_triggers_release_hook() -> None:
    released: list[str] = []
    settings = Settings(
        _env_file=None,
        llm_heavy_model_mutual_exclusion=True,
        llm_model_unload_on_role_switch=True,
    )
    manager = ModelLifecycleManager(settings, release_hook=lambda role: released.append(role))

    with manager.activate("chat", "chat-model"):
        pass
    with manager.activate("vision", "vision-model"):
        pass

    assert "chat" in released


def test_same_role_does_not_trigger_release() -> None:
    released: list[str] = []
    settings = Settings(_env_file=None, llm_heavy_model_mutual_exclusion=True)
    manager = ModelLifecycleManager(settings, release_hook=lambda role: released.append(role))

    with manager.activate("chat", "chat-model"):
        pass
    with manager.activate("chat", "chat-model"):
        pass

    assert released == []
