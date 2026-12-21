"""Bounded E2E/integration: ingest PDF -> retrieve visual evidence (deterministic doubles).

Covers D-10 visual flow with no real Qdrant/LLM/model downloads.
Spec anchors: SAD-04 §3/§8, SAD-03 §10.2/§10.4.
"""

from __future__ import annotations

from pathlib import Path

import fitz

from src.application.dtos.agent_dtos import InboundPayloadDTO
from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.application.use_cases.orchestrate_agent import OrchestrateAgentUseCase
from src.domain.models.agent import OrchestratorDecision
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.telemetry import LLMCallMetrics
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.llm_engine import ILLMEngine
from src.domain.ports.vector_repository import IVectorRepository
from src.infrastructure.adapters.pymupdf_adapter import PyMuPDFAdapter
from src.infrastructure.config.settings import Settings


class KeywordEmbedding(IEmbeddingService):
    def __init__(self, keyword: str) -> None:
        self._keyword = keyword.lower()

    def embed_text(self, text: str) -> EmbeddingVector:
        lowered = text.lower()
        score = lowered.count(self._keyword)
        return EmbeddingVector(values=(float(score), float(max(len(lowered), 1)), 1.0))

    def embed_batch(self, texts, batch_size=None):  # type: ignore[no-untyped-def]
        return [self.embed_text(text) for text in texts]

    def dimension(self) -> int:
        return 3

    def model_name(self) -> str:
        return "keyword-test"


class InMemoryVectorRepository(IVectorRepository):
    def __init__(self) -> None:
        self.chunks: list[ManualChunk] = []
        self.vectors: list[EmbeddingVector] = []

    def ensure_collection(self, vector_size: int) -> None:
        return None

    def upsert(self, chunks, vectors) -> None:  # type: ignore[no-untyped-def]
        if len(chunks) != len(vectors):
            raise ValueError("length mismatch")
        self.chunks.extend(chunks)
        self.vectors.extend(vectors)

    def search(self, query_vector, limit: int = 5, min_score: float = 0.0):  # type: ignore[no-untyped-def]
        return list(self.chunks[:limit])

    def count(self) -> int:
        return len(self.chunks)

    def exists_by_id(self, point_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        return any(chunk.metadata.get("file_hash") == file_hash for chunk in self.chunks)

    def clear(self) -> None:
        self.chunks.clear()
        self.vectors.clear()

    def list_sources(self) -> list[str]:
        return sorted(
            {
                str(chunk.metadata.get("source", ""))
                for chunk in self.chunks
                if chunk.metadata.get("source")
            }
        )

    def delete_by_source(self, source: str) -> None:
        keep = [
            (chunk, vector)
            for chunk, vector in zip(self.chunks, self.vectors, strict=True)
            if chunk.metadata.get("source") != source
        ]
        self.chunks = [chunk for chunk, _ in keep]
        self.vectors = [vector for _, vector in keep]


class FakeLLM(ILLMEngine):
    def get_orchestrator_decision(self, user_input: str, has_image: bool) -> OrchestratorDecision:
        return OrchestratorDecision(
            razonamiento="visual",
            herramienta="analizar_imagen",
            parametro=user_input,
        )

    def generate_response(self, context, user_input, *, attach_images=True):  # type: ignore[no-untyped-def]
        return "Respuesta con evidencia visual."

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        return "Análisis visual determinista."

    def health_check(self) -> bool:
        return True

    def consume_call_metrics(self) -> LLMCallMetrics | None:
        return None


def _make_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Sensor de temperatura", fontsize=16)
    page.insert_text(
        (72, 110),
        "Parrafo previo inmediato con detalle del sensor de temperatura.",
        fontsize=10,
    )
    page.insert_text((72, 150), "Figura 1: Sensor de temperatura", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pixmap.set_rect(pixmap.irect, (10, 20, 30))
    page.insert_image(fitz.Rect(72, 170, 180, 260), pixmap=pixmap)
    doc.save(str(path))
    doc.close()


def test_visual_flow_ingest_then_orchestrate_returns_evidence(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sensor.pdf"
    _make_pdf(pdf_path)

    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        raw_files_path="raw",
        extracted_images_path="extracted_images",
        ingest_max_workers=1,
    )
    embedding = KeywordEmbedding("sensor")
    repo = InMemoryVectorRepository()
    llm = FakeLLM()
    extractor = PyMuPDFAdapter(settings)

    ingest = IngestManualUseCase(
        extractor=extractor,
        repository=repo,
        embedding=embedding,
        settings=settings,
    )
    report = ingest.execute(IngestionRequestDTO(file_paths=(pdf_path,)))

    assert report.documents_processed == 1
    assert report.chunks_indexed > 0
    assert repo.count() == report.chunks_indexed

    orchestrator = OrchestrateAgentUseCase(
        llm_engine=llm,
        vector_repo=repo,
        embedding=embedding,
        settings=settings,
    )
    result = orchestrator.execute(
        InboundPayloadDTO(user_input="muestrame el sensor de temperatura")
    )

    assert result.used_tool == "analizar_imagen"
    assert result.is_degraded is False
    assert len(result.visual_evidence) >= 1
    evidence = result.visual_evidence[0]
    assert evidence.page == 1
    assert "sensor" in evidence.image_title.lower() or "sensor" in evidence.document_title.lower()

    visual_chunks = [c for c in repo.chunks if c.is_visual]
    assert visual_chunks
    assert "visual_kind" in visual_chunks[0].metadata
    assert "visual_representation_type" in visual_chunks[0].metadata


class FakeLLMWithVision(FakeLLM):
    def __init__(self) -> None:
        self.vision_calls: list[tuple[str, str | None]] = []

    def check_role_availability(self):
        from src.domain.models.service_status import (
            LLMServiceStatus,
            RoleAvailability,
            RoleAvailabilityReason,
            ServiceRole,
        )

        return LLMServiceStatus(
            text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
            vision=RoleAvailability(ServiceRole.VISION, True, RoleAvailabilityReason.OK),
        )

    def analyze_image(self, image_path: str, question: str | None = None) -> str:
        self.vision_calls.append((image_path, question))
        return "| Parametro | Valor |\n| --- | --- |\n| Voltaje | 5V |\n| Corriente | 1A |"


def _make_table_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Tabla 1: Parametros electricos", fontsize=14)
    page.insert_text((72, 100), "Valores nominales del sistema.", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pixmap.set_rect(pixmap.irect, (10, 20, 30))
    page.insert_image(fitz.Rect(72, 130, 240, 260), pixmap=pixmap)
    doc.save(str(path))
    doc.close()


def test_visual_flow_vlm_enriches_degraded_table(tmp_path: Path) -> None:
    pdf_path = tmp_path / "tabla.pdf"
    _make_table_pdf(pdf_path)

    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        raw_files_path="raw",
        extracted_images_path="extracted_images",
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )
    embedding = KeywordEmbedding("parametros")
    repo = InMemoryVectorRepository()
    llm = FakeLLMWithVision()
    extractor = PyMuPDFAdapter(settings)

    ingest = IngestManualUseCase(
        extractor=extractor,
        repository=repo,
        embedding=embedding,
        settings=settings,
        llm_engine=llm,
    )
    report = ingest.execute(IngestionRequestDTO(file_paths=(pdf_path,)))

    assert report.documents_processed == 1
    visual_chunks = [c for c in repo.chunks if c.is_visual]
    assert visual_chunks
    visual = visual_chunks[0]
    assert visual.metadata["visual_kind"] == "table"
    assert visual.metadata["visual_representation_source"] == "vlm"
    assert visual.metadata["visual_degraded"] is False
    assert "| Voltaje | 5V |" in str(visual.metadata.get("table_markdown", ""))
    assert llm.vision_calls

    orchestrator = OrchestrateAgentUseCase(
        llm_engine=llm,
        vector_repo=repo,
        embedding=embedding,
        settings=settings,
    )
    result = orchestrator.execute(InboundPayloadDTO(user_input="muestrame parametros electricos"))

    assert result.used_tool == "analizar_imagen"
    assert result.is_degraded is False
