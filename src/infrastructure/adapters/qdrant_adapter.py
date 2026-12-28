# Spec anchor: [[spec-multimodal-flows]] · [[spec-technical-debt]]
# Spec anchor: [[spec-phase4-a-ingest-integrity]] §12.4 (Zero-Log)
# src/infrastructure/adapters/qdrant_adapter.py
import logging
from collections.abc import Mapping, Sequence

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    HasIdCondition,
    IsEmptyCondition,
    MatchValue,
    PayloadField,
    PointStruct,
    SparseIndexParams,
    SparseVector,
    SparseVectorParams,
    VectorParams,
)

from src.domain.exceptions.core_errors import VectorStorageError
from src.domain.models.document import ManualChunk
from src.domain.models.embedding import EmbeddingVector
from src.domain.models.visual_coverage import (
    VISUAL_ENRICHMENT_STATE_KEY,
    VISUAL_STATE_PENDING,
    VISUAL_STATES,
)
from src.domain.ports.embedding_service import IEmbeddingService
from src.domain.ports.vector_repository import IVectorRepository
from src.domain.ports.visual_enrichment_ledger import (
    IPendingVisualSelector,
    IVisualStatePromoter,
)
from src.infrastructure.adapters.embedding_adapter import SentenceTransformerEmbeddingAdapter
from src.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

MICRO_BATCH_SIZE = 250

QDRANT_DEFAULT_LOCAL_PATH = "./.qdrant_data"

DENSE_VECTOR_NAME = "dense"
SPARSE_VECTOR_NAME = "sparse"


class QdrantAdapter(IVectorRepository, IPendingVisualSelector, IVisualStatePromoter):
    """Qdrant adapter with centralized settings and micro-batched upserts."""

    def __init__(
        self,
        settings: Settings,
        embedding: IEmbeddingService | None = None,
    ) -> None:
        self._settings = settings
        self._collection_name = settings.qdrant_collection_name
        self._vector_dim = settings.embedding_vector_dim
        self._embedding: IEmbeddingService = embedding or SentenceTransformerEmbeddingAdapter(
            settings=settings
        )
        self._local_fallback_path = (
            settings.qdrant_default_local_path.strip() or QDRANT_DEFAULT_LOCAL_PATH
        )
        try:
            from fastembed import SparseTextEmbedding

            self._sparse_model = SparseTextEmbedding(model_name="Qdrant/bm25")
        except Exception as exc:
            logger.warning(
                "SparseEmbeddingUnavailable | falling back to dense-only | error_type=%s",
                type(exc).__name__,
            )
            self._sparse_model = None

        location = settings.qdrant_url.strip()
        if location.startswith("http://") or location.startswith("https://"):
            try:
                self._client = QdrantClient(
                    url=location, timeout=int(settings.qdrant_timeout_seconds)
                )
                self._client.get_collections()
                logger.info("QDRANT_STORAGE | action=connected | mode=remote")
            except Exception as e:
                logger.warning(
                    "QDRANT_STORAGE | action=fallback_local | reason=remote_unavailable "
                    "| error_type=%s",
                    type(e).__name__,
                )
                self._client = QdrantClient(path=self._local_fallback_path)
        else:
            local_path = location or self._local_fallback_path
            logger.info("QDRANT_STORAGE | action=connected | mode=local")
            self._client = QdrantClient(path=local_path)

    def has_data(self) -> bool:
        try:
            if not self._client.collection_exists(collection_name=self._collection_name):
                return False
            count = self._client.count(collection_name=self._collection_name)
            return count.count > 0
        except Exception:
            return False

    def _ensure_collection(self) -> None:
        try:
            if not self._client.collection_exists(collection_name=self._collection_name):
                self._client.create_collection(
                    collection_name=self._collection_name,
                    vectors_config={
                        DENSE_VECTOR_NAME: VectorParams(
                            size=self._vector_dim, distance=Distance.COSINE
                        )
                    },
                    sparse_vectors_config={
                        SPARSE_VECTOR_NAME: SparseVectorParams(index=SparseIndexParams())
                    },
                )
        except Exception as exc:
            raise VectorStorageError(
                "Imposible verificar o estructurar la coleccion en Qdrant.", exc
            ) from exc

    def ensure_collection(self, vector_dim: int) -> None:
        self._vector_dim = vector_dim
        self._ensure_collection()

    @staticmethod
    def _build_payload(chunk: ManualChunk, tenant_id: str | None = None) -> dict[str, object]:
        """Build the Qdrant payload, preserving enriched visual context fields."""
        payload: dict[str, object] = {
            "chunk_id": str(chunk.chunk_id),
            "content": chunk.content,
            "is_visual": bool(chunk.is_visual),
            "page": int(chunk.page),
            "section": chunk.section,
            "document_id": str(chunk.document_id) if chunk.document_id else None,
            "source": chunk.metadata.get("source") or chunk.metadata.get("filename"),
            "filename": chunk.metadata.get("filename")
            or (
                str(chunk.metadata.get("source")).split("/")[-1]
                if chunk.metadata.get("source")
                else None
            ),
        }
        if tenant_id:
            payload["tenant_id"] = tenant_id
        if chunk.embedding_text and chunk.embedding_text.strip():
            # Preserve the canonical dense recipe so query-time re-scoring uses
            # exactly the same representation that produced the stored vector.
            payload["embedding_text"] = chunk.embedding_text
        for key, value in chunk.metadata.items():
            if isinstance(value, str | int | float | bool) and key not in payload:
                payload[key] = value
        return payload

    def upsert(self, chunks: Sequence[ManualChunk], vectors: Sequence[EmbeddingVector]) -> None:
        self._ensure_collection()
        if len(chunks) != len(vectors):
            raise VectorStorageError("chunks and vectors length mismatch.")

        total = len(chunks)
        for start in range(0, total, MICRO_BATCH_SIZE):
            end = min(start + MICRO_BATCH_SIZE, total)
            batch_chunks = list(chunks[start:end])
            batch_vectors = list(vectors[start:end])
            batch_texts = [chunk.content for chunk in batch_chunks]
            sparse_embeddings = []
            if self._sparse_model is not None:
                try:
                    sparse_embeddings = list(self._sparse_model.embed(batch_texts))
                except Exception:
                    sparse_embeddings = []
            points: list[PointStruct] = []
            for idx, (chunk, vec) in enumerate(zip(batch_chunks, batch_vectors, strict=False)):
                sparse_emb = sparse_embeddings[idx] if idx < len(sparse_embeddings) else None
                vector_payload: dict[str, object] = {DENSE_VECTOR_NAME: vec.to_list()}
                if sparse_emb is not None:
                    try:
                        sparse_dict = sparse_emb.as_dict()
                        indices = sparse_dict.get("indices") or sparse_dict.get("id") or []
                        values = sparse_dict.get("values") or sparse_dict.get("value") or []
                        if indices and values:
                            vector_payload[SPARSE_VECTOR_NAME] = SparseVector(
                                indices=[int(i) for i in indices],
                                values=[float(v) for v in values],
                            )
                    except Exception as exc:
                        logger.debug(
                            "SPARSE_VECTOR_SKIPPED | chunk_id=%s | error=%s", chunk.chunk_id, exc
                        )
                payload_dict = self._build_payload(chunk, self._settings.tenant_id)
                point_id_int = chunk.chunk_id.stable_point_id()
                points.append(
                    PointStruct(
                        id=point_id_int,
                        vector=vector_payload,  # type: ignore[arg-type]
                        payload=payload_dict,
                    )
                )
            try:
                self._client.upsert(collection_name=self._collection_name, points=points)
                logger.info(
                    f"Indexacion exitosa: {len(points)} fragmentos guardados en "
                    f"'{self._collection_name}' ({end}/{total})."
                )
            except Exception as exc:
                logger.error(
                    "VECTOR_PERSISTENCE | action=failed | error_type=%s", type(exc).__name__
                )
                raise VectorStorageError("Fallo en la persistencia vectorial.", exc) from exc

    def search(
        self, query_vector: EmbeddingVector, limit: int, min_score: float
    ) -> list[ManualChunk]:
        import time

        retrieval_start = time.perf_counter()
        self._ensure_collection()
        try:
            dense_results = self._client.search(
                collection_name=self._collection_name,
                query_vector=(DENSE_VECTOR_NAME, query_vector.to_list()),
                limit=limit * 4,
            )
        except Exception:
            try:
                dense_results = self._client.search(
                    collection_name=self._collection_name,
                    query_vector=query_vector.to_list(),
                    limit=limit * 4,
                )
            except Exception as exc:
                logger.error("VECTOR_SEARCH | action=failed | error_type=%s", type(exc).__name__)
                raise VectorStorageError(
                    "Fallo en la ejecucion de consulta vectorial.", exc
                ) from exc

        sparse_results = []
        if self._sparse_model is not None:
            try:
                from qdrant_client.models import NamedSparseVector, SparseVector

                sparse_embeddings = list(self._sparse_model.embed([""]))
                sparse_dict = sparse_embeddings[0].as_dict()
                indices = sparse_dict.get("indices") or sparse_dict.get("id") or []
                values = sparse_dict.get("values") or sparse_dict.get("value") or []
                if indices and values:
                    sparse_results = self._client.search(
                        collection_name=self._collection_name,
                        query_vector=NamedSparseVector(
                            name=SPARSE_VECTOR_NAME,
                            vector=SparseVector(
                                indices=[int(i) for i in indices],
                                values=[float(v) for v in values],
                            ),
                        ),
                        limit=limit * 4,
                    )
            except Exception as exc:
                logger.warning(
                    "SPARSE_SEARCH | falling back to dense-only | error_type=%s",
                    type(exc).__name__,
                )

        scores: dict[str, float] = {}
        payloads: dict[str, dict[str, object]] = {}
        for rank, hit in enumerate(dense_results):
            key = str(hit.id)
            scores[key] = scores.get(key, 0.0) + 1.0 / (60.0 + rank + 1.0)
            payloads[key] = hit.payload or {}
        for rank, hit in enumerate(sparse_results):
            key = str(hit.id)
            scores[key] = scores.get(key, 0.0) + 1.0 / (60.0 + rank + 1.0)
            if key not in payloads:
                payloads[key] = hit.payload or {}

        ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:limit]
        retrieval_elapsed = time.perf_counter() - retrieval_start
        logger.info("HYBRID_SEARCH_TIMING | retrieval_s=%.3f", retrieval_elapsed)
        return [
            self._chunk_from_payload(payloads.get(key) or {}, fallback_id=key)
            for key, _rrf_score in ranked
        ]

    @staticmethod
    def _chunk_from_payload(
        payload_raw: Mapping[str, object], *, fallback_id: str = ""
    ) -> ManualChunk:
        """Rebuild a domain chunk from a stored payload (Zero-Log fields only)."""
        from src.domain.models.ids import ChunkId

        chunk_id_raw = payload_raw.get("chunk_id") or fallback_id
        page_val = payload_raw.get("page", 1)
        try:
            if page_val is None:
                page_int = 1
            elif isinstance(page_val, int):
                page_int = page_val
            elif isinstance(page_val, float):
                page_int = int(page_val)
            else:
                page_int = int(str(page_val))
        except Exception:
            page_int = 1
        section_val = payload_raw.get("section")
        section_str = str(section_val) if section_val is not None else None
        embedding_text_val = payload_raw.get("embedding_text")
        embedding_text = (
            embedding_text_val
            if isinstance(embedding_text_val, str) and embedding_text_val.strip()
            else None
        )
        metadata_dict: dict[str, str | int | float | bool] = {}
        for key, value in payload_raw.items():
            if key == "embedding_text":
                continue
            if isinstance(value, str | int | float | bool):
                metadata_dict[key] = value
        return ManualChunk(
            chunk_id=ChunkId(str(chunk_id_raw)),
            content=str(payload_raw.get("content", "")),
            is_visual=bool(payload_raw.get("is_visual", False)),
            page=page_int,
            section=section_str,
            metadata=metadata_dict,
            embedding_text=embedding_text,
        )

    def count(self) -> int:
        self._ensure_collection()
        return self._client.count(collection_name=self._collection_name).count

    def exists_by_id(self, chunk_id: str) -> bool:
        return False

    def exists_by_file_hash(self, file_hash: str) -> bool:
        """Return whether the collection already holds points for this file hash."""
        if not file_hash:
            return False
        self._ensure_collection()
        tenant_id = str(getattr(getattr(self, "_settings", None), "tenant_id", "") or "")
        count_filter = (
            Filter(
                must=[
                    FieldCondition(
                        key="file_hash",
                        match=MatchValue(value=file_hash),
                    )
                ],
                should=[
                    FieldCondition(
                        key="tenant_id",
                        match=MatchValue(value=tenant_id),
                    ),
                    IsEmptyCondition(is_empty=PayloadField(key="tenant_id")),
                ],
            )
            if tenant_id
            else Filter(
                must=[
                    FieldCondition(
                        key="file_hash",
                        match=MatchValue(value=file_hash),
                    )
                ]
            )
        )
        try:
            result = self._client.count(
                collection_name=self._collection_name,
                count_filter=count_filter,
                exact=True,
            )
        except Exception as exc:
            raise VectorStorageError(
                "Fallo al comprobar la huella del documento en Qdrant.", exc
            ) from exc
        return result.count > 0

    def list_pending(self, tenant_id: str, limit: int) -> list[ManualChunk]:
        """Scroll pending visual units strictly scoped to one tenant."""
        if limit <= 0:
            return []
        self._ensure_collection()
        try:
            records, _ = self._client.scroll(
                collection_name=self._collection_name,
                scroll_filter=Filter(
                    must=[
                        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
                        FieldCondition(
                            key=VISUAL_ENRICHMENT_STATE_KEY,
                            match=MatchValue(value=VISUAL_STATE_PENDING),
                        ),
                        FieldCondition(key="is_visual", match=MatchValue(value=True)),
                    ]
                ),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        except Exception as exc:
            raise VectorStorageError(
                "Fallo al seleccionar unidades visuales pendientes.", exc
            ) from exc
        return [
            self._chunk_from_payload(record.payload or {}, fallback_id=str(record.id))
            for record in records
        ]

    def promote(self, tenant_id: str, chunk_ids: Sequence[str], state: str) -> int:
        """Promote visual state only for points owned by ``tenant_id``."""
        from src.domain.models.ids import ChunkId

        if state not in VISUAL_STATES:
            raise ValueError("unknown visual state")
        if not chunk_ids:
            return 0
        if len(set(chunk_ids)) != len(chunk_ids):
            raise ValueError("duplicate chunk id")
        self._ensure_collection()
        point_ids: list[int | str] = [ChunkId(chunk_id).stable_point_id() for chunk_id in chunk_ids]
        try:
            owned = self._client.count(
                collection_name=self._collection_name,
                count_filter=Filter(
                    must=[
                        HasIdCondition(has_id=point_ids),
                        FieldCondition(key="tenant_id", match=MatchValue(value=tenant_id)),
                    ]
                ),
                exact=True,
            ).count
        except Exception as exc:
            raise VectorStorageError(
                "Fallo al verificar la propiedad de unidades visuales.", exc
            ) from exc
        if owned != len(point_ids):
            logger.warning(
                "VISUAL_STATE | action=rejected | reason=tenant_or_missing | "
                "requested=%d | owned=%d",
                len(point_ids),
                owned,
            )
            return 0
        try:
            self._client.set_payload(
                collection_name=self._collection_name,
                payload={VISUAL_ENRICHMENT_STATE_KEY: state},
                points=point_ids,
            )
        except Exception as exc:
            raise VectorStorageError("Fallo al promover el estado visual.", exc) from exc
        return owned

    def clear(self) -> None:
        try:
            if self._client.collection_exists(collection_name=self._collection_name):
                self._client.delete_collection(collection_name=self._collection_name)
                logger.info("QDRANT_PURGE | collection=%s | action=deleted", self._collection_name)
        except Exception as exc:
            logger.error(
                "QDRANT_PURGE | collection=%s | action=delete_failed | error=%s",
                self._collection_name,
                exc,
            )
            raise VectorStorageError("Fallo al limpiar la coleccion vectorial.", exc) from exc
        self._ensure_collection()
        logger.info("QDRANT_PURGE | collection=%s | action=recreated_empty", self._collection_name)

    def list_sources(self) -> list[str]:
        self._ensure_collection()
        sources: set[str] = set()
        offset = None
        seen_offsets: set[object] = set()
        try:
            while True:
                records, next_offset = self._client.scroll(
                    collection_name=self._collection_name,
                    limit=256,
                    offset=offset,
                    with_payload=True,
                    with_vectors=False,
                )
                for record in records:
                    payload = record.payload or {}
                    source = payload.get("source")
                    if source:
                        sources.add(str(source))
                if next_offset is None or next_offset == offset or next_offset in seen_offsets:
                    break
                seen_offsets.add(next_offset)
                offset = next_offset
        except Exception as exc:
            raise VectorStorageError("Fallo al listar fuentes vectoriales.", exc) from exc
        return sorted(sources)

    def delete_by_source(self, source: str) -> None:
        self._ensure_collection()
        from qdrant_client.models import FieldCondition, Filter, MatchValue

        try:
            self._client.delete(
                collection_name=self._collection_name,
                points_selector=Filter(
                    must=[
                        FieldCondition(key="source", match=MatchValue(value=source)),
                    ]
                ),
            )
        except Exception as exc:
            raise VectorStorageError("Fallo al eliminar la fuente vectorial.", exc) from exc

    # --- Backward-compatible helpers ---
    def save_chunks(self, chunks: list[ManualChunk]) -> None:
        vectors = self._embedding.embed_chunks(chunks)
        self.upsert(chunks, vectors)

    def search_similar(self, query: str, limit: int = 3) -> list[ManualChunk]:
        query_vector = self._embedding.embed_text(query)
        return self.search(query_vector, limit=limit, min_score=0.20)
