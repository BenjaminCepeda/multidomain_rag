"""TDD: SAD-17 Adenda D v2 — append-only, tenant-isolated Zero-Log router evidence."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.domain.models.router_diagnostics import (
    BREAKER_CLOSED,
    CONTRAST_BASELINE,
    RoleResidencySnapshot,
    RouterBreakerState,
    RouterPhaseLatency,
    RouterTurnEvidence,
)
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.router_diagnostics import FileRouterEvidenceStore


def _settings(tmp_path: Path) -> Settings:
    return Settings(_env_file=None, data_files_path=str(tmp_path / "data"))


def _evidence(turn_id: str, tenant_id: str = "default") -> RouterTurnEvidence:
    return RouterTurnEvidence(
        turn_id=turn_id,
        tenant_id=tenant_id,
        latency=RouterPhaseLatency(
            connect_seconds=0.1,
            ttfb_seconds=0.0,
            transport_seconds=19.9,
            total_seconds=20.0,
            timeout_budget_seconds=20.0,
            router_prompt_chars=620,
            payload_bytes=2100,
        ),
        degradation_code="router_timeout",
        breaker=RouterBreakerState(state=BREAKER_CLOSED, consecutive_failures=1),
        residency=RoleResidencySnapshot(text_resident=True, vision_resident=False),
        sequential=True,
        single_tenant=True,
        effective_concurrency=1,
        contrast_mode=CONTRAST_BASELINE,
        contrast_configuration_code="read_timeout_20s",
        decision_produced=False,
    )


def test_records_append_only_and_reads_back_per_tenant(tmp_path: Path) -> None:
    store = FileRouterEvidenceStore(_settings(tmp_path))
    first = _evidence("turn_1", "tenant_a")
    second = _evidence("turn_2", "tenant_a")
    other = _evidence("turn_1", "tenant_b")

    store.record(first)
    store.record(second)
    store.record(other)

    tenant_a = store.read("tenant_a")
    assert len(tenant_a) == 2
    assert [e.turn_id for e in tenant_a] == ["turn_1", "turn_2"]
    assert all(e.tenant_id == "tenant_a" for e in tenant_a)
    assert [e.turn_id for e in store.read("tenant_b")] == ["turn_1"]
    assert [e.turn_id for e in store.read("tenant_a", turn_id="turn_2")] == ["turn_2"]
    assert store.read("tenant_a", turn_id="turn_3") == ()

    path = store.path("tenant_a")
    assert path.is_file()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 2


def test_persisted_payload_contains_no_free_text_paths_or_prompts(tmp_path: Path) -> None:
    store = FileRouterEvidenceStore(_settings(tmp_path))
    store.record(_evidence("turn_1"))

    raw = store.path("default").read_text(encoding="utf-8")
    parsed = json.loads(raw.strip())
    assert set(parsed) <= {
        "turn_id",
        "tenant_id",
        "latency",
        "degradation_code",
        "breaker",
        "residency",
        "sequential",
        "single_tenant",
        "effective_concurrency",
        "contrast_mode",
        "contrast_configuration_code",
        "decision_produced",
    }
    assert "consult" not in raw.lower()
    assert "/home/" not in raw
    assert "http://" not in raw


@pytest.mark.parametrize("tenant", ["../escape", "bad/tenant", "tenant..x", ""])
def test_tenant_identifier_cannot_escape_partition(tmp_path: Path, tenant: str) -> None:
    store = FileRouterEvidenceStore(_settings(tmp_path))
    with pytest.raises(ValueError):
        store.read(tenant)
    with pytest.raises(ValueError):
        store.record(_evidence("turn_1", tenant))


def test_corrupt_and_cross_tenant_records_are_discarded_by_closed_reason(
    tmp_path: Path,
) -> None:
    store = FileRouterEvidenceStore(_settings(tmp_path))
    store.record(_evidence("turn_1", "tenant_a"))
    path = store.path("tenant_a")
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{not json}\n")
        handle.write(json.dumps({"turn_id": "x", "tenant_id": "tenant_b"}) + "\n")

    assert [e.turn_id for e in store.read("tenant_a")] == ["turn_1"]
