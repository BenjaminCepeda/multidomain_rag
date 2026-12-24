"""TDD: SAD-18 passive vision gate in the deferred enrichment lane."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from src.application.use_cases.enrich_pending_visual import EnrichPendingVisualUseCase
from src.domain.models.service_status import (
    LLMServiceStatus,
    RoleAvailability,
    RoleAvailabilityReason,
    ServiceRole,
)
from src.domain.services.vision_readiness import (
    VISION_MEMORY_BUDGET_EXCEEDED,
    VISION_OUTCOME_TRACEABLE_DEGRADATION,
    VISION_ROLE_UNAVAILABLE,
    VisionReadiness,
)
from src.infrastructure.persistence.ingestion_manifest import (
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)

from .test_enrich_pending_visual_p3c import TABLE, ScriptedVLM
from .test_ingest_manual_p0 import Repo, _chunk, _images
from .test_ingest_manual_p2 import Emb
from .test_ingest_manual_p3b import FakeLedger, _settings


class ReadinessProvider:
    def __init__(self, readiness: VisionReadiness) -> None:
        self.readiness = readiness
        self.calls = 0

    def check_vision_readiness(self) -> VisionReadiness:
        self.calls += 1
        return self.readiness


def _readiness(*, vision: bool = True, budget_mb: int = 512) -> VisionReadiness:
    return VisionReadiness(
        status=LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(
                ServiceRole.VISION,
                vision,
                RoleAvailabilityReason.OK if vision else RoleAvailabilityReason.UNAVAILABLE,
            ),
        ),
        memory_budget_mb=budget_mb,
        estimated_vision_role_mb=512,
        precheck_seconds=0.01,
    )


@pytest.mark.parametrize(
    ("readiness", "code"),
    [
        (_readiness(vision=False), VISION_ROLE_UNAVAILABLE),
        (_readiness(budget_mb=128), VISION_MEMORY_BUDGET_EXCEEDED),
    ],
)
def test_deferred_lane_defers_without_vlm_or_manifest_mutation(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, readiness: VisionReadiness, code: str
) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    repo = Repo()
    vlm = ScriptedVLM((TABLE,))
    provider = ReadinessProvider(readiness)
    settings = _settings(tmp_path)
    store = FileManifestStore(settings)
    uc = EnrichPendingVisualUseCase(
        selector=ledger,
        promoter=ledger,
        repository=repo,
        embedding=Emb(),
        llm_engine=vlm,
        settings=settings,
        manifest_store=store,
        checkpoint_registry=FileCheckpointRegistry(store),
        integrity_verifier=ManifestIntegrityVerifier(),
        readiness_provider=provider,
    )
    caplog.set_level(logging.INFO)

    result = uc.execute("tenant-a")

    assert provider.calls == 1
    assert vlm.calls == 0
    assert ledger.promotions == []
    assert repo.upserted == []
    assert result.selected == 1
    assert result.enriched == 0
    assert result.degradation_code == code
    assert result.vision_outcome == VISION_OUTCOME_TRACEABLE_DEGRADATION
    assert "VISION_PRECHECK" in caplog.text
    assert f"code={code}" in caplog.text


def test_deferred_lane_proceeds_when_role_resident(tmp_path: Path) -> None:
    images = _images(tmp_path, 1)
    ledger = FakeLedger([_chunk("a.pdf", 0, images[0])])
    provider = ReadinessProvider(_readiness())
    settings = _settings(tmp_path)
    store = FileManifestStore(settings)
    uc = EnrichPendingVisualUseCase(
        selector=ledger,
        promoter=ledger,
        repository=Repo(),
        embedding=Emb(),
        llm_engine=ScriptedVLM((TABLE,)),
        settings=settings,
        manifest_store=store,
        checkpoint_registry=FileCheckpointRegistry(store),
        integrity_verifier=ManifestIntegrityVerifier(),
        readiness_provider=provider,
    )

    result = uc.execute("tenant-a")

    assert provider.calls == 1
    assert result.enriched == 1
    assert result.degradation_code is None
