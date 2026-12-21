import logging
from collections.abc import Sequence
from pathlib import Path

import pytest

from src.application.dtos.ingestion_dtos import IngestionRequestDTO
from src.application.use_cases.ingest_manual import IngestManualUseCase
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.ids import ChunkId, DocumentId
from src.domain.ports.document_extractor import IDocumentExtractor
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.services.file_fingerprint import compute_file_sha256
from src.infrastructure.config.settings import Settings


class StubExtractor(IDocumentExtractor):
    def __init__(self, chunks: list[ManualChunk]) -> None:
        self._chunks = chunks
        self.calls: list[tuple[str, str | None]] = []

    def extract_chunks(self, file_path: str, file_hash: str | None = None) -> list[ManualChunk]:
        self.calls.append((file_path, file_hash))
        return list(self._chunks)


class RecordingEmbedding(IEmbeddingService):
    def __init__(self) -> None:
        self.seen: list[str] = []

    def embed_text(self, text: str) -> EmbeddingVector:
        return EmbeddingVector(values=(0.1, 0.2))

    def embed_batch(
        self, texts: Sequence[str], batch_size: int | None = None
    ) -> list[EmbeddingVector]:
        self.seen.extend(texts)
        return [EmbeddingVector(values=(0.1, 0.2)) for _ in texts]

    def dimension(self) -> int:
        return 2

    def model_name(self) -> str:
        return "recording"


class RecordingRepository(IVectorRepository):
    def __init__(self, indexed_hashes: set[str] | None = None) -> None:
        self.upserted: list[ManualChunk] = []
        self.indexed_hashes = set(indexed_hashes or set())
        self.hash_checks: list[str] = []

    def ensure_collection(self, vector_dim: int) -> None:
        return None

    def upsert(self, chunks: Sequence[ManualChunk], vectors: Sequence[EmbeddingVector]) -> None:
        self.upserted.extend(chunks)
        for chunk in chunks:
            file_hash = chunk.metadata.get("file_hash")
            if isinstance(file_hash, str):
                self.indexed_hashes.add(file_hash)

    def search(
        self, query_vector: EmbeddingVector, limit: int, min_score: float
    ) -> list[ManualChunk]:
        return []

    def count(self) -> int:
        return len(self.upserted)

    def exists_by_id(self, chunk_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        self.hash_checks.append(file_hash)
        return file_hash in self.indexed_hashes

    def clear(self) -> None:
        self.upserted.clear()

    def list_sources(self) -> list[str]:
        return []

    def delete_by_source(self, source: str) -> None:
        return None


def _chunk(
    index: int, content: str, embedding_text: str | None = None, *, is_visual: bool = False
) -> ManualChunk:
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source("manual.pdf"),
            section=None,
            page=1,
            index=index,
        ),
        content=content,
        page=1,
        embedding_text=embedding_text,
        is_visual=is_visual,
    )


def test_ingestion_embeds_compact_text_and_logs_phase_metrics(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake-pdf")

    secret_content = "CONTENIDO_DOCUMENTAL_SECRETO_QUE_NO_DEBE_APARECER_EN_LOGS"
    visual = _chunk(
        0,
        secret_content,
        embedding_text="[IMAGEN] Figura compacta del flujo",
        is_visual=True,
    )
    text = _chunk(1, "Linea tecnica del manual.")
    embedding = RecordingEmbedding()
    repository = RecordingRepository()
    extractor = StubExtractor([visual, text])
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        embedding_batch_size=16,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
    )

    caplog.set_level(logging.INFO)
    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 2
    assert extractor.calls == [(str(source), compute_file_sha256(source))]
    assert embedding.seen == ["[IMAGEN] Figura compacta del flujo", "Linea tecnica del manual."]
    assert repository.upserted == [visual, text]
    expected_chars = sum(len(chunk.embedding_input) for chunk in (visual, text))

    metrics = next(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("INGEST_METRICS")
    )
    assert "extract_s=" in metrics
    assert "embed_s=" in metrics
    assert "upsert_s=" in metrics
    assert "chunks=2" in metrics
    assert "visuals=1" in metrics
    assert f"embedded_chars={expected_chars}" in metrics
    assert "micro_batch_size=250" in metrics
    assert "embed_batch_size=16" in metrics
    assert secret_content not in caplog.text


def test_ingestion_skips_files_already_indexed_by_file_hash(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"%PDF-duplicate")
    file_hash = compute_file_sha256(source)
    extractor = StubExtractor([_chunk(0, "Texto sensible del manual.")])
    embedding = RecordingEmbedding()
    repository = RecordingRepository(indexed_hashes={file_hash})
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
    )

    caplog.set_level(logging.INFO)
    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.documents_processed == 0
    assert result.chunks_indexed == 0
    assert result.skipped_duplicates == 1
    assert extractor.calls == []
    assert embedding.seen == []
    assert repository.upserted == []
    assert repository.hash_checks == [file_hash]
    assert "INGEST_SKIP" in caplog.text
    assert "Texto sensible" not in caplog.text


def test_ingestion_skips_identical_file_twice_in_same_request(tmp_path: Path) -> None:
    first = tmp_path / "manual.pdf"
    second = tmp_path / "manual_copy.pdf"
    first.write_bytes(b"same-binary-payload")
    second.write_bytes(b"same-binary-payload")
    expected_hash = compute_file_sha256(first)
    extractor = StubExtractor([_chunk(0, "Linea tecnica del manual.")])
    embedding = RecordingEmbedding()
    repository = RecordingRepository()
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(first, second)))

    assert result.documents_processed == 1
    assert result.chunks_indexed == 1
    assert result.skipped_duplicates == 1
    assert len(extractor.calls) == 1
    assert extractor.calls[0] == (str(first), expected_hash)
    assert repository.upserted == [_chunk(0, "Linea tecnica del manual.")]


def test_ingestion_fails_open_when_hash_lookup_errors(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"hash-lookup-error")

    class FailingLookupRepository(RecordingRepository):
        def exists_by_file_hash(self, file_hash: str) -> bool:
            raise RuntimeError("vector store unavailable")

    extractor = StubExtractor([_chunk(0, "Linea tecnica del manual.")])
    embedding = RecordingEmbedding()
    repository = FailingLookupRepository()
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.documents_processed == 1
    assert result.chunks_indexed == 1
    assert result.skipped_duplicates == 0
    assert repository.upserted


def test_ingestion_enriches_degraded_visual_with_vlm(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake-pdf-vlm")
    file_hash = compute_file_sha256(source)
    image_path = tmp_path / "img.png"
    image_path.write_bytes(b"fakepng")

    class FakeVisionLLM:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append((image_path, question))
            return "| Param | Valor |\n| --- | --- |\n| V | 5V |"

    visual = ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(str(source)),
            section=None,
            page=1,
            index=0,
        ),
        content="Tabla 1\nContexto: datos",
        page=1,
        is_visual=True,
        metadata={
            "source": "manual.pdf",
            "file_hash": file_hash,
            "visual_kind": "table",
            "visual_representation_type": "table",
            "visual_degraded": True,
            "degradation_reason": "table_structure_unavailable",
            "table_markdown": "",
            "image_path": str(image_path),
        },
    )
    extractor = StubExtractor([visual])
    embedding = RecordingEmbedding()
    repository = RecordingRepository()
    llm = FakeVisionLLM()
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
        llm_engine=llm,  # type: ignore[arg-type]
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 1
    assert llm.calls
    stored = repository.upserted[0]
    assert stored.metadata["visual_degraded"] is False
    assert stored.metadata["visual_representation_source"] == "vlm"
    assert "| V | 5V |" in str(stored.metadata.get("table_markdown", ""))


def test_ingestion_enriches_degraded_analytic_figure_with_vlm(tmp_path: Path) -> None:
    source = tmp_path / "figure.pdf"
    source.write_bytes(b"fake-pdf-figure")
    file_hash = compute_file_sha256(source)
    image_path = tmp_path / "img.png"
    image_path.write_bytes(b"fakepng")

    class FakeVisionLLM:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append((image_path, question))
            return "La diapositiva muestra la evolucion cronologica de NBS."

    visual = ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(str(source)),
            section=None,
            page=8,
            index=0,
        ),
        content="[IMAGEN] Diapositiva 8",
        page=8,
        is_visual=True,
        metadata={
            "source": "figure.pdf",
            "file_hash": file_hash,
            "visual_kind": "figure",
            "visual_treatment": "vlm_deep_analysis",
            "visual_degraded": False,
            "degradation_reason": "",
            "surrounding_text_context": "",
            "image_title": "",
            "table_markdown": "",
            "image_path": str(image_path),
        },
    )
    extractor = StubExtractor([visual])
    embedding = RecordingEmbedding()
    repository = RecordingRepository()
    llm = FakeVisionLLM()
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repository,
        embedding=embedding,
        settings=settings,
        llm_engine=llm,  # type: ignore[arg-type]
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 1
    assert len(llm.calls) == 1
    stored = repository.upserted[0]
    assert stored.metadata["visual_representation_source"] == "vlm"
    assert "evolucion cronologica" in stored.content


def test_ingestion_skips_decorative_visual_even_with_vlm(tmp_path: Path) -> None:
    source = tmp_path / "decorative.pdf"
    source.write_bytes(b"fake")
    image_path = tmp_path / "icon.png"
    image_path.write_bytes(b"png")

    class FailIfCalledLLM:
        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            raise AssertionError("VLM must not be called for decorative visuals")

    visual = ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source(str(source)),
            section=None,
            page=1,
            index=0,
        ),
        content="[IMAGEN] icono",
        page=1,
        is_visual=True,
        metadata={
            "visual_kind": "decorative",
            "visual_treatment": "skip_decorative",
            "visual_degraded": False,
            "image_path": str(image_path),
        },
    )
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )
    use_case = IngestManualUseCase(
        extractor=StubExtractor([visual]),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=settings,
        llm_engine=FailIfCalledLLM(),  # type: ignore[arg-type]
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 1


def _vlm_visual(index: int, page: int, **metadata: object) -> ManualChunk:
    base: dict[str, object] = {
        "source": "manual.pdf",
        "file_hash": "abc123",
        "visual_degraded": False,
        "degradation_reason": "",
        "surrounding_text_context": "",
        "image_title": "",
    }
    base.update(metadata)
    return ManualChunk(
        chunk_id=ChunkId.build(
            document_id=DocumentId.from_source("manual.pdf"),
            section=None,
            page=page,
            index=index,
        ),
        content=f"[IMAGEN] visual {index}",
        page=page,
        is_visual=True,
        metadata=base,
    )


def _available_status():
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


def _vlm_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )


def test_non_degraded_analytic_chunk_is_enriched_when_policy_is_enabled(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")
    image = tmp_path / "grafico.png"
    image.write_bytes(b"png")

    class RecordingLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append(image_path)
            return (
                "QUE_MIDE: Temperatura\n"
                "EJES_O_LEYENDA: X=tiempo, Y=temperatura\n"
                "HALLAZGO: tendencia ascendente"
            )

    visual = _vlm_visual(
        0,
        4,
        visual_kind="chart",
        visual_treatment="structured_extract",
        visual_degraded=False,
        surrounding_text_context="El grafico describe la temperatura del reactor",
        image_path=str(image),
    )
    llm = RecordingLLM()
    use_case = IngestManualUseCase(
        extractor=StubExtractor([visual]),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=_vlm_settings(tmp_path),
        llm_engine=llm,  # type: ignore[arg-type]
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.chunks_indexed == 1
    assert llm.calls == [str(image)]


def test_canonical_vision_artifact_is_used_instead_of_original(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")
    original = tmp_path / "original.png"
    original.write_bytes(b"png")
    derivative = tmp_path / "vision.png"
    derivative.write_bytes(b"png")

    class RecordingLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls.append(image_path)
            return "QUE_MIDE: Caudal\nEJES_O_LEYENDA: X=tiempo\nHALLAZGO: estable"

    visual = _vlm_visual(
        0,
        5,
        visual_kind="figure",
        visual_treatment="vlm_deep_analysis",
        image_path=str(original),
        vision_path=str(derivative),
    )
    llm = RecordingLLM()
    use_case = IngestManualUseCase(
        extractor=StubExtractor([visual]),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=_vlm_settings(tmp_path),
        llm_engine=llm,  # type: ignore[arg-type]
    )

    use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert llm.calls == [str(derivative)]


def test_enrichment_summary_publishes_closed_reason_taxonomy_without_paths(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from src.domain.exceptions.core_errors import LLMInferenceError
    from src.domain.services.visual_enrichment import VLM_ENRICHMENT_POLICY_VERSION

    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")
    table_image = tmp_path / "tabla.png"
    table_image.write_bytes(b"png")
    chart_image = tmp_path / "grafico.png"
    chart_image.write_bytes(b"png")
    secret_marker = "/ruta/sensible/no-existe-secreto.png"

    class TaxonomyLLM:
        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            if image_path.endswith("tabla.png"):
                raise LLMInferenceError("detalle sensible del modelo")
            return "QUE_MIDE: Caudal\nEJES_O_LEYENDA: X=tiempo\nHALLAZGO: estable"

    chunks = [
        _vlm_visual(
            0,
            1,
            visual_kind="decorative",
            visual_treatment="skip_decorative",
            image_path=str(chart_image),
        ),
        _vlm_visual(
            1,
            2,
            visual_kind="table",
            visual_degraded=True,
            vision_path=str(table_image),
        ),
        _vlm_visual(
            2,
            3,
            visual_kind="chart",
            vision_path=str(chart_image),
        ),
        _vlm_visual(
            3,
            4,
            visual_kind="figure",
            image_path=secret_marker,
        ),
    ]
    caplog.set_level(logging.INFO)
    use_case = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=_vlm_settings(tmp_path),
        llm_engine=TaxonomyLLM(),  # type: ignore[arg-type]
    )

    use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    summary = next(
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith("VISUAL_ENRICHMENT_SUMMARY")
    )
    assert "enriched=1" in summary
    assert "degraded=1" in summary
    assert "omitted=2" in summary
    assert "reasons=asset_missing:1,decorative:1" in summary
    assert "degrade_reasons=vlm_unavailable:1" in summary
    assert "pre_degraded=1" in summary
    assert secret_marker not in caplog.text
    assert "detalle sensible" not in caplog.text

    assert VLM_ENRICHMENT_POLICY_VERSION == "1.1.0"


def test_ingestion_fails_fast_when_vlm_roles_unavailable(tmp_path: Path) -> None:
    from src.domain.exceptions.core_errors import LLMInferenceError
    from src.domain.models.service_status import (
        LLMServiceStatus,
        RoleAvailability,
        RoleAvailabilityReason,
        ServiceRole,
    )

    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")

    class UnavailableVisionLLM:
        def check_role_availability(self) -> LLMServiceStatus:
            return LLMServiceStatus(
                text=RoleAvailability(ServiceRole.TEXT, True, RoleAvailabilityReason.OK),
                vision=RoleAvailability(
                    ServiceRole.VISION, False, RoleAvailabilityReason.UNAVAILABLE
                ),
            )

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            raise AssertionError("must not enrich when precheck fails")

    extractor = StubExtractor([])
    repo = RecordingRepository()
    embedding = RecordingEmbedding()
    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        ingest_max_workers=1,
        ingest_vlm_enrichment_enabled=True,
    )
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repo,
        embedding=embedding,
        settings=settings,
        llm_engine=UnavailableVisionLLM(),  # type: ignore[arg-type]
    )

    with pytest.raises(LLMInferenceError) as exc:
        use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    msg = exc.value.message.lower()
    assert "visión" in msg or "vision" in msg
    assert "ingesta bloqueada" in msg
    assert extractor.calls == []
    assert repo.upserted == []


def test_ingestion_precheck_failure_blocks_before_extraction(tmp_path: Path) -> None:
    from src.domain.exceptions.core_errors import LLMInferenceError

    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")

    class BrokenPrecheckLLM:
        def check_role_availability(self) -> object:
            raise RuntimeError("boom /internal/endpoint")

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            raise AssertionError("must not be called")

    extractor = StubExtractor([])
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=Settings(
            _env_file=None,
            data_files_path=str(tmp_path / "data"),
            ingest_max_workers=1,
            ingest_vlm_enrichment_enabled=True,
        ),
        llm_engine=BrokenPrecheckLLM(),  # type: ignore[arg-type]
    )

    with pytest.raises(LLMInferenceError) as exc:
        use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    msg = exc.value.message.lower()
    assert "ingesta bloqueada" in msg
    assert "no se pudo verificar" in msg or "disponibilidad" in msg
    assert "/internal/endpoint" not in exc.value.message
    assert "boom" not in exc.value.message.lower()
    assert extractor.calls == []


def test_ingestion_caps_workers_to_one_when_vlm_enrichment_enabled(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")
    use_case = IngestManualUseCase(
        extractor=StubExtractor([]),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=Settings(
            _env_file=None,
            data_files_path=str(tmp_path / "data"),
            ingest_max_workers=4,
            ingest_vlm_enrichment_enabled=True,
        ),
        llm_engine=type(
            "L", (), {"check_role_availability": staticmethod(lambda: _available_status())}
        )(),  # type: ignore[arg-type]
    )
    assert use_case._effective_max_workers() == 1


def test_ingestion_keeps_configured_workers_when_vlm_disabled(tmp_path: Path) -> None:
    use_case = IngestManualUseCase(
        extractor=StubExtractor([]),
        repository=RecordingRepository(),
        embedding=RecordingEmbedding(),
        settings=Settings(
            _env_file=None,
            data_files_path=str(tmp_path / "data"),
            ingest_max_workers=4,
            ingest_vlm_enrichment_enabled=False,
        ),
    )
    assert use_case._effective_max_workers() == 4


def test_ingestion_aborts_on_sustained_vlm_unavailable_during_enrichment(tmp_path: Path) -> None:
    from src.domain.exceptions.core_errors import LLMInferenceError

    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")

    chunks = []
    for i in range(4):
        c = _vlm_visual(
            i,
            1,
            visual_kind="table",
            visual_degraded=True,
            degradation_reason="visual_text_too_short_for_context",
            image_paths=str(tmp_path / f"img{i}.png"),
            surrounding_text_context="texto",
            image_title="t",
        )
        (tmp_path / f"img{i}.png").write_bytes(b"fake")
        chunks.append(c)

    class AlwaysUnavailableLLM:
        def __init__(self) -> None:
            self.calls = 0

        def check_role_availability(self):
            return _available_status()

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            self.calls += 1
            raise LLMInferenceError("timeout")

    llm = AlwaysUnavailableLLM()
    repo = RecordingRepository()
    settings = _vlm_settings(tmp_path)
    use_case = IngestManualUseCase(
        extractor=StubExtractor(chunks),
        repository=repo,
        embedding=RecordingEmbedding(),
        settings=settings,
        llm_engine=llm,  # type: ignore[arg-type]
    )

    with pytest.raises(LLMInferenceError) as exc:
        use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    # fail-fast: do not keep grinding all visuals, do not persist partial corpus
    assert llm.calls < len(chunks)
    msg = exc.value.message.lower()
    assert "visión" in msg or "vision" in msg or "vlm" in msg or "sostenida" in msg
    assert repo.upserted == []


def test_ingestion_skips_role_precheck_when_vlm_disabled(tmp_path: Path) -> None:
    source = tmp_path / "manual.pdf"
    source.write_bytes(b"fake")

    class ShouldNotBeCheckedLLM:
        def check_role_availability(self) -> object:
            raise AssertionError("precheck must not run when VLM enrichment is disabled")

        def analyze_image(self, image_path: str, question: str | None = None) -> str:
            raise AssertionError("must not be called")

    visual = _chunk(0, "texto")
    extractor = StubExtractor([visual])
    repo = RecordingRepository()
    use_case = IngestManualUseCase(
        extractor=extractor,
        repository=repo,
        embedding=RecordingEmbedding(),
        settings=Settings(
            _env_file=None,
            data_files_path=str(tmp_path / "data"),
            ingest_max_workers=1,
            ingest_vlm_enrichment_enabled=False,
        ),
        llm_engine=ShouldNotBeCheckedLLM(),  # type: ignore[arg-type]
    )

    result = use_case.execute(IngestionRequestDTO(file_paths=(source,)))

    assert result.documents_processed == 1
    assert result.chunks_indexed == 1
