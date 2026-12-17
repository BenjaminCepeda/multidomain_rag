# SAD-03 · Contratos y esquemas (Contract-First)

Registro de contratos vigentes, definidos primero en tipos y puertos antes que en adaptadores. Toda modificación de firma debe actualizar este nodo y [[.ai-wiki/00-spec-matrix]] en la misma iteración.

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-technical-debt]], [[.ai-wiki/spec-adr-observed]].

## 1. Puertos del dominio (`src/domain/ports/`)

| Puerto | Métodos | Contrato observable |
|---|---|---|
| `IEmbeddingService` | `embed_text(str) -> EmbeddingVector`; `embed_batch(Sequence[str], batch_size=None) -> list[EmbeddingVector]`; `embed_chunks(Sequence[ManualChunk]) -> list[EmbeddingVector]` (concreto); `dimension() -> int`; `model_name() -> str` | `embed_chunks` usa `chunk.embedding_input`, que prioriza `embedding_text` compacto sobre `content` |
| `ILLMEngine` | `get_orchestrator_decision(str, bool) -> OrchestratorDecision`; `generate_response(Sequence[str], str, *, attach_images=True) -> str`; `analyze_image(str, str|None) -> str`; `health_check() -> bool`; `consume_call_metrics() -> LLMCallMetrics|None` (default neutro) | `attach_images` es la compuerta de modalidad; las métricas son por hilo y se consumen una sola vez |
| `IVectorRepository` | `ensure_collection(int)`; `upsert(Sequence[ManualChunk], Sequence[EmbeddingVector])`; `search(EmbeddingVector, int, float) -> list[ManualChunk]`; `count()`; `exists_by_id(str)`; `exists_by_file_hash(str)`; `clear()`; `list_sources()`; `delete_by_source(str)` | `upsert` exige longitudes iguales; la búsqueda devuelve VOs de dominio reconstruidos desde payload |
| `IDocumentExtractor` | `extract_chunks(file_path: str, file_hash: str|None=None) -> list[ManualChunk]` | Lanza `DataIncompleteError` si el archivo no existe, está corrupto o falla la huella |
| `IAudioService` | `is_stt_available()`, `is_tts_available()`, `listen() -> str`, `speak(str) -> None` | `listen`/`speak` lanzan `HardwareDegradationError` en la implementación actual |

## 2. Objetos de valor (inmutables, `frozen=True`)

| Tipo | Campos / reglas | Archivo |
|---|---|---|
| `ChunkId` | `value: str` no vacío; `build(doc_id, section, page, index)` con `page>=1`, `index>=0`; `from_content(...)` con SHA-256; `stable_point_id()` = SHA-256 enmascarado a 63 bits | `domain/models/ids.py` |
| `DocumentId` | `value: UUID`; `from_source(path)` = UUID5 sobre ruta resuelta normalizada | `domain/models/ids.py` |
| `EmbeddingVector` | `values: tuple[float,...]` no vacío y numérico; `dimension`, `to_list()` | `domain/models/embedding.py` |
| `ManualChunk` | `chunk_id`, `content`, `page`, `section`, `is_visual`, `document_id`, `metadata`, `embedding_text`; `embedding_input` aplica la receta canónica | `domain/models/document.py` |
| `OrchestratorDecision` | `razonamiento`, `herramienta` ∈ `ALLOWED_TOOLS`, `parametro` | `domain/models/agent.py` |
| `PhaseTimings`, `LLMCallMetrics`, `TurnTrace` | Telemetría numérica/booleana; `format_summary()` / `format_line()`; `unaccounted_seconds` nunca negativo | `domain/models/telemetry.py` |
| `VisualIntentDecision` | `is_visual`, `confidence`, `signals` (vocabulario fijo), `reason` | `domain/services/visual_intent.py` |

## 3. DTOs de aplicación (`src/application/dtos/`)

- `InboundPayloadDTO(user_input, image_path=None, telemetry_meta=None)`.
- `OutboundResponseDTO(response_text, is_degraded, used_tool, error_log=None, elapsed_seconds=0.0, timings=None, visual_evidence=(), turn_id=None)`.
- `VisualEvidenceDTO(image_path, image_title, document_title, page, thumbnail_path, original_path, vision_path)` con `display_path`, `analysis_path` y `caption`.
- `IngestionRequestDTO(file_paths: tuple[Path,...], force_reindex=False, policy_override=None)`.
- `IngestionResultDTO(documents_processed, chunks_indexed, skipped_duplicates, failed_files, duration_seconds)`.

> `force_reindex` y `policy_override` son campos del contrato pero hoy no alteran el flujo (D-06).

## 4. Errores de dominio

`DomainBaseError(message, original_exception)` → `HardwareDegradationError`, `LLMInferenceError` → `UnsupportedVisionModelError`, `VectorStorageError`, `DataIncompleteError`. Los adaptadores traducen errores de librería a estos tipos; los casos de uso degradan a `OutboundResponseDTO(is_degraded=True, error_log=<código>)`.

## 5. Contrato externo del LLM (OpenAI-compatible)

- `POST {llm_endpoint}/chat/completions`; `GET {llm_endpoint}/models` para health (caché 30 s por defecto).
- **Router:** `response_format = {"type":"json_schema","json_schema":{...strict...}}` con `herramienta` enumerada (`buscar_manual`, `analizar_imagen`, `responder_directo`), `temperature=0`, `max_tokens=48`, `chat_template_kwargs.enable_thinking=false`, sufijo `/no_think` para Qwen3.
- **Generación:** `messages[0].content` textual con prefijo `Contexto técnico / Pregunta del usuario`; imágenes como `image_url` con data-URI base64 cuando `attach_images` y el presupuesto lo permiten; modelo `llm_model_vision` si hay imágenes adjuntas, si no `llm_model_chat`.
- **Visión:** prompt acotado a 500 chars de consulta, `max_tokens=512`, detección de rechazo multimodal por códigos 400/422 y marcadores de error → `UnsupportedVisionModelError`.
- **Métricas:** `operation` ∈ `route|generate|vision`, `status` ∈ `ok|timeout|unavailable|circuit_open|http_error|transport_error|protocol_error|multimodal_rejected|vision_unsupported`.

## 6. Esquema de la colección Qdrant

| Elemento | Definición |
|---|---|
| Colección | `technical_docs` (configurable) |
| Dense | named vector `dense`, `size=embedding_vector_dim` (1024), `Distance.COSINE` |
| Sparse | named vector `sparse`, `SparseVectorParams(index=SparseIndexParams())`, modelo `Qdrant/bm25` (fastembed) |
| Point ID | `ChunkId.stable_point_id()` (uint64 con máscara 63 bits) |
| Payload | `chunk_id`, `content`, `is_visual`, `page`, `section`, `document_id`, `source`, `filename`, `embedding_text` (opcional) + metadatos escalares: `file_hash`, `image_path(s)`, `vision_path(s)`, `thumb_path(s)`, `image_sha256`, `image_title`, `theme_summary`, `surrounding_text_context`, `document_title`, `vision_*`, etc. |
| Fusión | RRF `1/(60+rank+1)` sobre dense `limit*4` y sparse `limit*4`; se devuelven los primeros `limit` |

## 7. Contrato de telemetría (Zero-Log)

`TURN_TRACE | turn_id | tool | route_ms | embed_ms | retrieval_ms | evidence_ms | prompt_ms | image_prep_ms | vision_ms | inference_ms | total_ms | unaccounted_ms | images | images_skipped | image_bytes | pixels | payload_bytes | context_chars | truncated | degraded | degraded_phase | error_code | status`.
Prohibido registrar contenido de documentos, consultas, transcripciones, Base64 ni rutas absolutas; los mensajes de error del servidor se redactan antes de loguear.

## 8. Contratos de UI

- Gradio `Blocks` con `allowed_paths = [data_root]`.
- Galería de evidencia usa `thumbnail_path`/`display_path`; el original queda bajo demanda.
- `run_ingestion` es un generador que reporta progreso por `queue.Queue` desde un `threading.Thread(daemon=True)`.

## 9. Trazabilidad

Los comentarios `Spec anchor: [[.ai-wiki/spec-contracts-schemas]]` en `src/domain/ports/**` y `src/domain/models/**` cierran el ciclo código → especificación. Los cambios de contrato requieren actualizar este nodo, [[.ai-wiki/spec-multimodal-flows]] y [[.ai-wiki/00-spec-matrix]] en la misma rama.
