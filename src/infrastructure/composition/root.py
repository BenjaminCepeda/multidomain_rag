# Spec anchor: [[spec-legacy-baseline]] · [[spec-local-environment]]
# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] §13
# Spec anchor: [[spec-phase4-a-ingest-integrity]] §13 (Adenda E)
# src/infrastructure/composition/root.py
from dataclasses import dataclass

from src.application.use_cases.enrich_pending_visual import EnrichPendingVisualUseCase
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.application.use_cases.manage_sources import ManageSourcesUseCase
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.source_purge_invalidation import ITenantRunStatePurger
from src.domain.services.visual_coverage import MetadataVisualCoverageReader
from src.infrastructure.adapters.embedding_adapter import SentenceTransformerEmbeddingAdapter
from src.infrastructure.adapters.local_llm_adapter import LocalLLMAdapter
from src.infrastructure.adapters.pymupdf_adapter import PyMuPDFAdapter
from src.infrastructure.adapters.qdrant_adapter import QdrantAdapter
from src.infrastructure.adapters.stt_adapter import STTAdapter
from src.infrastructure.config.settings import Settings
from src.infrastructure.persistence.contention_diagnostics import FileContentionDiagnostics
from src.infrastructure.persistence.ingestion_manifest import (
    FileCheckpointRegistry,
    FileManifestStore,
    ManifestIntegrityVerifier,
)
from src.infrastructure.persistence.router_diagnostics import FileRouterEvidenceStore


@dataclass
class ApplicationContext:
    settings: Settings
    llm: LocalLLMAdapter
    vector_repo: QdrantAdapter
    embedding: IEmbeddingService
    extractor: PyMuPDFAdapter
    stt: STTAdapter
    ingest_use_case: IngestManualUseCase
    enrich_visual_use_case: EnrichPendingVisualUseCase
    orchestrate_use_case: OrchestrateAgentUseCase
    manage_sources_use_case: ManageSourcesUseCase


class CompositionRoot:
    """Single construction site for the application object graph."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()

    def build(self) -> ApplicationContext:
        embedding: IEmbeddingService = SentenceTransformerEmbeddingAdapter(settings=self.settings)
        vector_repo = QdrantAdapter(settings=self.settings, embedding=embedding)
        llm = LocalLLMAdapter(settings=self.settings)
        extractor = PyMuPDFAdapter(settings=self.settings)
        stt = STTAdapter(
            model_size=self.settings.stt_model_size,
            device=self.settings.stt_device,
        )
        manifest_store = FileManifestStore(self.settings)
        checkpoint_registry = FileCheckpointRegistry(manifest_store)
        contention = (
            FileContentionDiagnostics(self.settings)
            if self.settings.ingest_contention_diagnostics_enabled
            else None
        )

        ingest_uc = IngestManualUseCase(
            extractor=extractor,
            repository=vector_repo,
            embedding=embedding,
            settings=self.settings,
            llm_engine=llm if self.settings.ingest_vlm_enrichment_enabled else None,
            manifest_store=manifest_store,
            checkpoint_registry=checkpoint_registry,
            integrity_verifier=ManifestIntegrityVerifier(),
        )
        enrich_visual_uc = EnrichPendingVisualUseCase(
            selector=vector_repo,
            promoter=vector_repo,
            repository=vector_repo,
            embedding=embedding,
            llm_engine=llm,
            settings=self.settings,
            manifest_store=manifest_store,
            checkpoint_registry=checkpoint_registry,
            integrity_verifier=ManifestIntegrityVerifier(),
            latency_recorder=contention,
            contention_reader=contention,
            readiness_provider=llm,
        )
        orchestrate_uc = OrchestrateAgentUseCase(
            llm_engine=llm,
            vector_repo=vector_repo,
            embedding=embedding,
            settings=self.settings,
            coverage_reader=MetadataVisualCoverageReader(),
            readiness_provider=llm,
            router_telemetry_provider=llm,
            router_evidence_recorder=FileRouterEvidenceStore(self.settings),
            contrast_mode=self.settings.router_contrast_mode,
            contrast_configuration_code=self.settings.router_contrast_configuration_code,
        )
        run_state_purgers: list[ITenantRunStatePurger] = [manifest_store]
        if contention is not None:
            run_state_purgers.append(contention)
        manage_sources_uc = ManageSourcesUseCase(
            repository=vector_repo,
            settings=self.settings,
            run_state_purgers=tuple(run_state_purgers),
            runtime_invalidators=(ingest_uc, llm),
        )

        return ApplicationContext(
            settings=self.settings,
            llm=llm,
            vector_repo=vector_repo,
            embedding=embedding,
            extractor=extractor,
            stt=stt,
            ingest_use_case=ingest_uc,
            enrich_visual_use_case=enrich_visual_uc,
            orchestrate_use_case=orchestrate_uc,
            manage_sources_use_case=manage_sources_uc,
        )
