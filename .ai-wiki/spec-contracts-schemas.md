# SAD-03 · Contratos y esquemas (Contract-First)

Registro de contratos vigentes, definidos primero en tipos y puertos antes que en adaptadores. Toda modificación de firma debe actualizar este nodo y [[.ai-wiki/00-spec-matrix]] en la misma iteración.

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-architecture-target]], [[.ai-wiki/spec-technical-debt]], [[.ai-wiki/spec-adr-observed]].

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

Los comentarios `Spec anchor: [[.ai-wiki/spec-contracts-schemas]]` en `src/domain/ports/**`, `src/domain/models/**` y `src/domain/services/visual_enrichment_policy.py` (incl. `src/domain/ports/visual_enrichment_cache.py` y `src/domain/services/visual_enrichment_cache.py`, §10.9) cierran el ciclo código → especificación. Los cambios de contrato requieren actualizar este nodo, [[.ai-wiki/spec-multimodal-flows]] y [[.ai-wiki/00-spec-matrix]] en la misma rama.

## 10. Contratos esperados — acuerdos multimodales (2026-12-17, objetivo)

Especificación **contract-first** para la evolución acordada. No implementada en código en esta iteración; cualquier implementación debe cumplir este contrato y actualizar esta sección + [[.ai-wiki/00-spec-matrix]] en la misma rama.

### 10.1 Roles de modelo y configuración esperada

| Campo (Settings/contrato de config) | Tipo esperado | Regla |
|---|---|---|
| `llm_model_chat` | `str` | Modelo activo para router/síntesis textual/fallback texto |
| `llm_model_vision` | `str` | Modelo activo para interpretación visual y síntesis con imágenes |
| `llm_chat_endpoint` / `llm_vision_endpoint` (o endpoint único con selector) | `str` | Permite resolver el rol; si es endpoint único, el runtime debe garantizar exclusión mutua de carga pesada |
| `llm_heavy_model_mutual_exclusion` | `bool` (default `true`) | Prohíbe residencia simultánea chat pesado + visión pesada |
| `llm_model_unload_on_role_switch` | `bool` (default `true`) | Descarga/libera modelo inactivo antes de activar el otro rol |
| `ingest_peak_memory_budget_mb` | `int` (default `512`) | Presupuesto de contención de ingesta |

### 10.2 Metadatos mínimos de trazabilidad visual (payload/chunk)

Campos obligatorios en evidencia/chunk visual (existentes + reforzados):

| Campo | Tipo | Obligatorio | Nota |
|---|---|---:|---|
| `source` | `str` | sí | Nombre/ruta lógica de origen |
| `document_title` | `str` | sí | Título legible |
| `page` | `int` | sí | Página 1-based |
| `file_hash` | `str` | sí | SHA-256 del documento |
| `image_sha256` | `str` | sí para visual | Hash del derivado/imagen referenciada |
| `image_path` / `original_path` | `str` | sí para visual | Original |
| `vision_path` | `str` | sí para visual | Derivado para VLM |
| `thumb_path` | `str` | sí para visual | Miniatura UI |
| `caption` / `image_title` | `str` | condicional | Caption/pie cercano o extraído visualmente |
| `section` | `str` | recomendado | Sección/título cercano |

### 10.3 Contrato esperado de clasificación visual

Tipo esperado (dominio, nuevo VO/enum en implementación futura):

```text
VisualKind = enum { FIGURE, TABLE, FORMULA, CHART, DECORATIVE, UNKNOWN }
VisualTreatment = enum { VLM_DEEP_ANALYSIS, STRUCTURED_EXTRACT, SKIP_DECORATIVE, FALLBACK_TEXT }
```

Campos esperados en resultado de clasificación/extracción:
- `visual_kind: VisualKind`
- `treatment: VisualTreatment`
- `confidence: float` (0..1)
- `reason: str` (código corto, sin contenido sensible)
- `extracted_title_or_caption: str | None`
- `context_window: str | None` (ventana corta: título sección + caption/pie + párrafo previo inmediato)
- `trace`: `source`, `document_title`, `page`, `file_hash`, `image_sha256`

Regla: `DECORATIVE` => `treatment=SKIP_DECORATIVE`, no llamada VLM, no evidencia visual de respuesta; ante duda de valor analítico no marcar decorativa.

### 10.4 Contratos esperados por tipo visual

| Tipo | Campos de salida esperados | Restricción |
|---|---|---|
| Tabla (`TABLE`) | `table_markdown` (headers+rows intactas), `table_summary?` | Prohibido truncado ciego que rompa filas/columnas; segmentar por filas con marcador explícito |
| Fórmula (`FORMULA`) | `latex`, `variables[]` (`name`, `meaning?`, `unit?`), `context_note?` | LaTeX legible; variables/unidades solo si están en contexto cercano o visibles |
| Gráfico (`CHART`) | `what_it_measures`, `axes_or_legend`, `main_trend_or_finding`, `evidence_refs` | Síntesis estructurada anclada a `document_title/page/source` |
| Título/pie embebido | `extracted_title_or_caption`, `anchor_metadata` | Extraer desde imagen solo si falta texto previo externo; anclar con metadatos doc/página |
| Decorativa (`DECORATIVE`) | `skip_reason` | Sin análisis VLM profundo; sin indexación como evidencia analítica |

Campos de control implementados (Fase 3/4, metadata de chunk visual):
- `visual_representation_type`, `visual_degraded` (bool), `degradation_reason` (código trazable), `visual_representation_source` (`local`/`vlm`).
- Tabla: `table_markdown`; Fórmula: `latex`; Gráfico: `chart_what_it_measures`, `chart_axes_or_legend`, `chart_main_trend_or_finding`.
- La ruta VLM (Fase 4) enriquece chunks visuales analíticos elegibles con un artefacto canónico existente; fallos producen degradación trazable sin romper ingesta. La decisión de elegibilidad **no** depende de `visual_degraded` ni de `surrounding_text_context` (§10.7).
- `Settings.ingest_vlm_enrichment_enabled` controla explícitamente el enriquecimiento VLM en ingesta (default `False`). `CompositionRoot` inyecta `llm_engine` en `IngestManualUseCase` solo cuando el flag está activo; el lifecycle de modelos existente conserva exclusión mutua 32 GB.

### 10.5 Puertos/servicios esperados (hexagonal)

Sin romper puertos actuales; extensión prevista:

| Puerto/servicio | Responsabilidad | Notas |
|---|---|---|
| `IVisualClassifier` (nuevo, dominio/puerto) | Clasificar `VisualKind` y `VisualTreatment` con confianza/regla conservadora | Determinista/heurístico primero; VLM solo cuando aplique |
| `IVisualContextExtractor` (nuevo) | Construir ventana corta/cercana (título sección + caption/pie + párrafo previo inmediato) | Respeta trazabilidad y no inventa contexto |
| `IVisionModelAdapter` o extensión de `ILLMEngine` | Interpretación visual estructurada por tipo (tabla/fórmula/gráfico) | Debe respetar exclusión mutua de modelo pesado y presupuestos de payload |
| `IModelLifecycleManager` (infra/puerto) | Cargar/descargar/estado de modelos por rol | Garantiza no convivencia chat pesado + visión pesada; observabilidad de carga/descarga |

### 10.8 Contrato de disponibilidad de roles y precondición de ingesta VLM (v1.2.0)

Modelos de dominio (`src/domain/models/service_status.py`), sin endpoints, rutas, secretos ni payloads del proveedor:
- `ServiceRole`: `text | vision`.
- `RoleAvailabilityReason` (cerrado): `ok | unavailable | timeout | http_error | invalid_response | unknown`.
- `RoleAvailability(role, available, reason)`: invariante `available => ok`.
- `LLMServiceStatus(text, vision)`: `all_available` solo cuando ambos roles están disponibles.

Puerto `ILLMEngine.check_role_availability()` (pasivo, sin inferencia ni cambio de rol). Implementación por defecto conservadora: `unknown` no disponible. El adaptador local resuelve por una sola lectura `GET /models` y compara IDs configurados internamente; la comparación no se expone.

Precondición de ingesta: cuando `ingest_vlm_enrichment_enabled=true`, `IngestManualUseCase` exige `all_available` antes de extracción/enriquecimiento/indexación. Falla con `LLMInferenceError` de mensaje explícito y seguro; nunca crea corpus parcialmente enriquecido por indisponibilidad de rol. Si la verificación previa falla por excepción, también bloquea (fail-fast). Con flag desactivado no ejecuta precheck.

Guardia de integridad durante enriquecimiento: si el VLM habilitado queda indisponible de forma sostenida durante la ingesta (`vlm_unavailable`/`vlm_timeout`/`vision_unsupported` consecutivos), la ingesta aborta fail-fast con `LLMInferenceError` seguro antes de persistir; no se indexa corpus parcialmente enriquecido. Con VLM habilitado la contención efectiva se limita a 1 worker de ingesta para evitar inanición de cola sobre el semáforo de inferencia serial (32 GB).

Presentación "Estado de servicio": muestra disponibilidad independiente por rol (`LM Studio (texto)` / `LM Studio (visión)`) usando solo la consulta pasiva. No publica endpoints, IDs de modelo, rutas ni códigos internos.

Coherencia de tiempos: `llm_queue_timeout_seconds` debe ser >= `llm_vision_read_timeout_seconds` para evitar falsos `vlm_unavailable` por espera de cola bajo serialización de concurrencia=1 y exclusión mutua de 32 GB.

### 10.7 Contrato congelado: elegibilidad y artefacto canónico VLM (v1.1.0)

Servicio puro de dominio `src/domain/services/visual_enrichment_policy.py`, sin dependencias de transporte, sistema de archivos, MaaS ni infraestructura. `IngestManualUseCase` solo decide `flag && llm_engine` y consume el plan devuelto por el servicio.

**Elegibilidad (independiente de degradación/contexto):** son elegibles `table`, `formula`, `chart`, `figure` y `unknown` cuando hay flag + motor y existe un artefacto canónico. `visual_degraded` y `surrounding_text_context` se registran como telemetría (`pre_degraded`, `no_context`) pero **nunca** activan ni bloquean la llamada VLM. Se excluyen `decorative`, `treatment=skip_decorative`, tipos no analíticos y chunks ya enriquecidos con la versión vigente (`already_current`).

**Artefacto visual canónico (regla única, determinista):** precedencia `vision_path` → primer elemento de `vision_paths` → `image_path` → primer elemento de `image_paths`; se ignoran `thumb_path`/`thumb_paths` (solo previsualización). La extensión debe pertenecer al conjunto compartido `ALLOWED_VISUAL_ASSET_SUFFIXES`. El resolvedor lee únicamente metadatos del chunk: no infiere rutas de host ni construye rutas relativas a directorios de la estación. La existencia física se valida en la capa de aplicación con un código de omisión cerrado (`asset_missing`), sin exponer la ruta en logs.

**Taxonomía cerrada (Zero-Log):** omisión = `not_visual`, `decorative`, `unsupported_kind`, `no_asset`, `thumbnail_only`, `already_current`, `asset_missing`, `unexpected_error`; degradación = `vision_unsupported`, `vlm_unavailable`, `vlm_error`, `vlm_empty_response`, `vlm_output_unparseable`, `formula_not_structured`, `chart_partially_unresolved`. `VISUAL_ENRICHMENT_SUMMARY` publica contadores agregados por motivo, nunca paths, prompts, respuestas ni contenido documental.

**Idempotencia, reingesta y memoria:** `VLM_ENRICHMENT_POLICY_VERSION = "1.1.0"` se escribe en `visual_enrichment_policy_version` mediante `apply_visual_enrichment`. Un chunk con esa versión y `visual_representation_source=vlm` se omite (`already_current`). Cambiar el flag de `False` a `True`, cambiar la versión de política, el modelo de visión o la transformación de artefactos exige reingestar las fuentes para invalidar la representación previa; el índice Qdrant conserva el campo para auditar la versión. El grafo `maas` permanece aislado en el tenant `multidomian_rag`; la wiki y la bitácora no registran rutas ni secretos del entorno local.

### 10.6 Telemetría esperada (extensión Zero-Log)

Códigos/campos adicionales (sin contenido sensible):
- `model_role=chat|vision`, `model_switch_ms`, `model_unload_ms`, `resident_heavy_models` (contador/booleano), `visual_kind`, `visual_treatment`, `context_chars_before/after`, `decorative_skipped_count`.
- Códigos de degradación: `vision_model_unavailable`, `model_switch_failed`, `memory_budget_exceeded`, `visual_context_missing`, `table_structure_unreliable`, `formula_parse_low_confidence`, `decorative_skipped`.

La telemetría sigue prohibiendo consultas, contenido documental, transcripciones, Base64 y rutas absolutas.

### 10.9 Contrato de caché determinista de enriquecimiento visual (v1.0.0)

Puerto de dominio nuevo (sin ampliar puertos existentes): `IVisualEnrichmentCache` (`src/domain/ports/visual_enrichment_cache.py`).
- `get(key: VisualEnrichmentCacheKey) -> dict[str, object] | None`
- `put(key: VisualEnrichmentCacheKey, value: dict[str, object]) -> None`

`VisualEnrichmentCacheKey` (dominio, frozen): `tenant_id`, `asset_sha256` (identidad derivada del artefacto canónico), `policy_version`, `transform_version`, `visual_kind`. Sin rutas, secretos ni contenido documental.

Reglas:
- Partición obligatoria por `tenant_id` (aislamiento; sin reutilización cruzada).
- Validez condicionada a identidad derivada del activo + `VLM_ENRICHMENT_POLICY_VERSION` + `VISUAL_TRANSFORM_VERSION`.
- **No reutilizable/no almacenable**: resultados degradados o con razón `vlm_unavailable`, `vlm_timeout`, `vision_unsupported`, `vlm_empty_response`, `vlm_output_unparseable`, `vlm_error`, `formula_not_structured` u otro estado no determinista/degenerado. Solo se almacena representación VLM no degradada.
- Fallo de almacenamiento/lectura de caché: tratar como miss, log controlado (`VISUAL_ENRICHMENT_CACHE | action=miss|store_failed|lookup_failed | reason=<closed>`), nunca interrumpe la ingesta ni expone detalles.
- La caché no altera `ILLMEngine`, ni la composición principal, ni el preflight/abort fail-fast.

Telemetría cerrada (resumen de enriquecimiento): `cache_hits`, `cache_misses`, `cache_store_skipped_degraded`, `cache_lookup_failures`, `cache_store_failures`.

### 10.10 Contrato de guarda de disponibilidad VLM y telemetría de repetición/ahorro (P0, v1.0.0)

Servicios puros de dominio, sin dependencias de transporte, archivos, MaaS ni infraestructura:
- `src/domain/services/visual_enrichment_guard.py` (`VisualEnrichmentGuard`): máquina de estados de indisponibilidad sostenida, particionada por `tenant_id` (`dict[str, int]` protegido por `Lock`).
  - `UNAVAILABLE_REASONS = frozenset({"vlm_unavailable", "vlm_timeout", "vision_unsupported"})`.
  - `record_outcome(tenant_id, degraded, reason_code) -> bool`: incrementa la racha solo si `degraded` y `reason_code in UNAVAILABLE_REASONS`; cualquier inferencia efectiva no degradada o motivo no de indisponibilidad reinicia la racha a 0. Devuelve `True` cuando la racha alcanza `max_consecutive_unavailable` (default 2).
  - `is_blocked(tenant_id) -> bool`: `True` si la racha del inquilino alcanzó el umbral; bloquea nuevas inferencias para ese tenant sin afectar a otros.
  - `check_before_inference(tenant_id) -> None`: lanza `LLMInferenceError` seguro si bloqueado; se invoca **antes** de abrir ventanas de espera VLM.
  - **Neutralidad de la reutilización:** los hits de caché no incrementan ni reinician la racha (no contaminan el estado de indisponibilidad).
- `src/domain/services/visual_enrichment_telemetry.py` (`VisualEnrichmentTelemetry`): contadores cerrados y latencias acumuladas por tenant/lote, thread-safe.
  - Contadores: `chunks`, `eligible`, `reused`, `inferred`, `degraded`, `omitted`, `skipped_reasons`, `degrade_reasons`, `pre_degraded`, `no_context`, `cache_hits`, `cache_misses`, `cache_store_skipped_degraded`, `cache_lookup_failures`, `cache_store_failures`, `vlm_calls`.
  - Latencias (ms): `reuse_ms` (tiempo real de resolución por caché), `inference_ms` (inferencias efectivas no degradadas), `degraded_ms` (intentos degradados), `reuse_saved_ms` (ahorro estimado = `reused * mean_inference_ms`, usando la media de inferencias efectivas del lote o, si el lote fue 100% caliente, la media observada en corridas previas del mismo inquilino; 0 si no existe referencia), `reference_inference_ms` (base del estimado), `elapsed_ms`. Adenda P2.1: `queue_ms`, `role_ms` y `transport_ms` acumulan los sub-tramos Zero-Log que publica `LLMCallMetrics` (`queue_wait_seconds`, `role_activation_seconds`, `transport_seconds`) y `checkpoint_ms` acumula la consolidación de cada ventana; son acumuladores, no contadores, y no alteran `accounting`/`unaccounted`.
  - `enriched` = `reused + inferred` (nunca incluye degradados). `reused` y `inferred` son excluyentes y auditables por separado.
  - `render_summary(action)` produce una única línea `VISUAL_ENRICHMENT_SUMMARY | action=completed|aborted | ...` con taxonomía cerrada y Zero-Log: sin rutas, hashes, prompts, endpoints, IDs de modelo ni contenido documental.

Fronteras: no se amplía `ILLMEngine`, `IVisualEnrichmentCache` ni `CompositionRoot`. El caso de uso solo coordina plan → caché → guarda → inferencia → telemetría.

### 10.11 Contrato de contención adaptativa por tendencia de latencia y cuadratura contable (P1, v1.0.0)

Servicios puros de dominio, sin dependencias de transporte, archivos, MaaS ni infraestructura:
- `src/domain/services/visual_enrichment_pacer.py` (`VisualEnrichmentPacer`): estado de contención adaptativa y promedio móvil de **inferencias efectivas** por `tenant_id` (`deque` acotada, `Lock`).
  - Excluye reutilizaciones de caché y resultados degradados/timeout: solo alimenta el promedio móvil una inferencia VLM no degradada.
  - `record_effective_inference(tenant_id, latency_ms) -> CooldownDecision`: compara la latencia observada contra el promedio móvil **anterior**; si hay al menos 2 muestras, incremento `>= ingest_adaptive_cooldown_min_increase_ms` y `latency >= ingest_adaptive_cooldown_ratio * baseline`, emite `reason=latency_trend_elevated` con duración `min(max_ms, base_ms * min(2.0, latency / baseline))`. Sin tendencia: `reason=None`, `duration_ms=0.0`.
  - `start_batch(tenant_id)`: reinicia el presupuesto agregado de enfriamiento del lote sin borrar el promedio móvil del inquilino (coherencia temporal entre ventanas/corridas).
  - `acquire(tenant_id) -> tuple[str | None, float]`: consume la decisión pendiente, acota la espera al presupuesto restante del lote, duerme de forma controlada (`sleeper` inyectable, default `time.sleep`) y devuelve `(reason, duration_ms)`; si el presupuesto se agotó, devuelve `(cooldown_budget_exhausted, 0.0)` sin dormir y el llamador lo contabiliza aparte (no suma a `cooldown_events`/`cooldown_ms`). Agotado el presupuesto, la contención restante es la serialización VLM; límite de escalamiento para P3.
  - Taxonomía cerrada de motivo: `latency_trend_elevated`. Sin aborto propio: el corte global `scope=batch` ante indisponibilidad sostenida permanece en `VisualEnrichmentGuard`.
- Extensión de `src/domain/services/visual_enrichment_telemetry.py`: `eligible_omitted`, `aborted_pending`, `cooldown_events`, `cooldown_ms`, `cooldown_reasons` (taxonomía cerrada), `cooldown_budget_exhausted`, `windows`, `window_size`, `accounting=square|mismatch` y `unaccounted`.
  - **Cuadratura contable:** todo chunk `chunks` es `eligible` o `omitted` no elegible; todo chunk `eligible` se resuelve en exactamente uno de `reused`, `inferred`, `degraded` o `eligible_omitted`. `aborted_pending = max(0, eligible - (reused + inferred + degraded + eligible_omitted))` solo en `action=aborted` (0 en `completed`); `accounting=square` exige `eligible == reused + inferred + degraded + eligible_omitted + aborted_pending` y `chunks == eligible + omitted - eligible_omitted`; cualquier desviación publica `accounting=mismatch` con `unaccounted > 0`.
- `Settings` (configuración, sin cambiar contratos de puertos): `ingest_adaptive_cooldown_enabled`, `_window`, `_ratio`, `_min_increase_ms`, `_base_ms`, `_max_ms`, `_budget_ms`. Alineación: una espera individual nunca supera `llm_queue_timeout_seconds` ni `ingest_adaptive_cooldown_max_ms`, y el total por lote está acotado por `_budget_ms`. Ventanas acotadas de procesamiento alineadas con `ingestion_batch_size_extended`.

Fronteras: `ILLMEngine`, `IVisualEnrichmentCache` y `CompositionRoot` permanecen intactos. El caso de uso solo coordina plan → guarda → caché → enfriamiento → inferencia → telemetría → ventanas.


### 10.12 Contrato de resiliencia real, gobernanza de identidad y continuidad por ventanas (P2, v1.0.0)

Servicios puros de dominio, sin transporte, archivos, MaaS ni infraestructura; particionamiento estricto por `tenant_id` y taxonomías cerradas:

- **Extensión de `src/domain/services/visual_enrichment_pacer.py`**:
  - Taxonomía cerrada de motivo: `latency_trend_elevated`, `abrupt_engine_drop`, `cooldown_budget_exhausted`; estado de muestra base `baseline=insufficient|ready` (sin muestra base suficiente no se declara tendencia).
  - `record_effective_inference(tenant_id, latency_ms) -> CooldownDecision`: recalibrada a escala de decenas de segundos; `>= 3` muestras, `>= min_increase_ms`, `latency >= ratio * baseline`; duración `min(max_ms, base_ms * min(2.0, ratio))`.
  - `record_degraded_outcome(tenant_id, reason_code, latency_ms) -> CooldownDecision`: ante caída abrupta del motor (`vlm_timeout`/`vlm_unavailable`/`vision_unsupported` en la taxonomía cerrada), emite `abrupt_engine_drop` con espera acotada `min(max_ms, base_ms)`, sin borrar el promedio móvil ni alimentarlo con el degradado; nunca aborta (el corte global `scope=batch` sigue en `VisualEnrichmentGuard`).
  - `start_batch` / `acquire` / `moving_average` conservan su semántica: presupuesto agregado por lote, `sleeper` inyectable y ausencia de reutilización cruzada entre inquilinos.
- **`src/domain/services/visual_enrichment_identity.py`** (`VisualEnrichmentAdmission`, `AdmissionDecision`, `VisualEnrichmentCheckpoint`, `plan_artifact_cleanup`):
  - `admit(tenant_id, cache_key, *, force_reingest=False) -> AdmissionDecision`: `admit` (primera aparición canónica en la ventana), `duplicate` (derivado equivalente ya enviado en la misma ventana; se reutiliza la representación sin abrir otro turno de inferencia), `policy_override` (reingesta forzada/anulación explícita de política, auditable, sin reutilización de caché ni persistencia de degradados).
  - Unicidad de envío: registro por `(tenant_id, cache_key)` dentro de la ventana activa; `start_window(window_id)` reinicia el alcance de la ventana conservando la identidad global del lote. Correlación opaca `run_id`/`window_id` (UUID hex, sin rutas ni hashes crudos).
  - `VisualEnrichmentCheckpoint`: registro inmutable por ventana cerrada (`tenant_id`, `run_id`, `window_index`, `window_count`, `chunks_persisted`, `degraded_persisted=0`, `accounting=square`); una ventana con cualquier degradado se pone en cuarentena y no se consolida.
  - `plan_artifact_cleanup(chunks, images_root) -> tuple[str, ...]`: calcula únicamente derivados (`vision_path`/`vision_paths`/`thumb_path`/`thumb_paths`) contenidos estrictamente bajo `images_root` para ventanas no consolidadas; nunca incluye originales ni artefactos de ventanas confirmadas. Sin logging de rutas.
- **Extensión de `src/domain/services/visual_enrichment_telemetry.py`**: `dedup_collapsed`, `policy_overrides`, `dispatch_unique`, `windows_committed`, `windows_quarantined`, `checkpoints`, `artifacts_cleaned`, `artifact_cleanup_failures`, `run_id` opaco y `baseline=insufficient|ready`. Cuadratura P1 intacta (`accounting=square|mismatch`, `aborted_pending`, `unaccounted`).
- **`Settings`** (sin cambios en `ILLMEngine`, `IVisualEnrichmentCache` ni `CompositionRoot`): recalibración `ingest_adaptive_cooldown_min_increase_ms=3000`, `_base_ms=8000`, `_max_ms=20000`, `_budget_ms=60000`, `_ratio=1.10`, `_window=5`; `ingest_vlm_force_reingest=False` (anulación explícita), `ingest_diagnostics_enabled=False` (diagnóstico opt-in de desarrollo/pruebas), `ingest_artifact_cleanup_enabled=True`. Validadores: `base <= max`, `max_ms/1000 <= llm_queue_timeout_seconds`, `queue_timeout >= vision_read_timeout`, `budget_ms >= max_ms`.

Fronteras: precedencia canónica de activo analítico (`vision_path` → `vision_paths` → `image_path` → `image_paths`, miniaturas excluidas) y longitud/calidad de derivados sin cambios; cualquier experimento de compresión queda fuera de esta especificación.

**Adenda P2.1 (hotfix quirúrgico, sin cambio de contrato de puertos):** `INGEST_CONFIG` distingue `configured`, `effective`, `max_workers` y `source=vlm_serial_guard|settings.ingest_max_workers` (el guardrail de 1 worker VLM nunca se atribuye a `.env`). `LLMCallMetrics` añade `role_activation_seconds` y `transport_seconds` con default `0.0` (compatibles); el resumen agrega `queue_ms`/`role_ms`/`transport_ms`/`checkpoint_ms`. `VISUAL_ENRICHMENT_CHECKPOINT` publica `requested` para hacer visible una persistencia parcial. `windows_committed` y `checkpoints` avanzan juntos solo por ventana limpia consolidada: ante aborto, la ventana activa y posteriores no se persisten y los checkpoints previos permanecen. Timeouts: visión `120 s`, cola `120 s`, texto/generación `300 s` (legado) con `effective_generation_read_timeout_seconds` (el presupuesto dedicado explícito gana; si no, el global legado).

### 10.13 Puertos segregados de invalidación tras purga (Adenda E, SAD-16 §13)

`src/domain/ports/source_purge_invalidation.py` define dos contratos ABC separados por responsabilidad (ISP), sin dependencias de infraestructura:

- `ITenantRunStatePurger.purge_tenant_runs(tenant_id) -> None`: elimina el estado durable de corridas/ventanas y diagnósticos del tenant indicado; implementado por `FileManifestStore` y `FileContentionDiagnostics`.
- `IRuntimeStateInvalidator.invalidate_runtime_state(tenant_id) -> None`: descarta estado en memoria de la corrida anterior (caché visual, referencias de latencia, breaker, caché de salud, rol/modelo activo); implementado por `IngestManualUseCase` y `LocalLLMAdapter`.

`ManageSourcesUseCase.clear_all()` acepta ambos como coordinadores opcionales y aplica cada invalidación de forma aislada y Zero-Log tras completar el purge vectorial/físico. La invalidación no altera políticas de degradación ni autoriza inferencia de prueba.

[[.ai-wiki/00-spec-matrix]] · [[.ai-wiki/spec-phase4-a-ingest-integrity]] · [[.ai-wiki/spec-phase4-c-visual-role-lifecycle]]
