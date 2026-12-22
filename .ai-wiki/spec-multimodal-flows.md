# SAD-04 · Flujos vigentes de ingesta, recuperación y multimodalidad

Descripción ejecutable de lo que ocurre hoy. No propone cambios; las desviaciones frente al objetivo están en [[.ai-wiki/spec-legacy-baseline]] y [[.ai-wiki/spec-technical-debt]].

Volver a [[.ai-wiki/00-spec-matrix]] · Ver también [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-legacy-baseline]], [[.ai-wiki/spec-technical-debt]].

## 1. Flujo de ingesta (`IngestManualUseCase.execute`)

1. Validar rutas: descartar vacías, inexistentes y no-archivo; registrar `INGEST_SKIP`.
2. Calcular `compute_file_sha256` en bloques de 1 MB (`domain/services/file_fingerprint.py`).
3. Deduplicar: duplicados dentro del lote y contra `IVectorRepository.exists_by_file_hash`; contar `skipped_duplicates`.
4. Extraer en paralelo con `ThreadPoolExecutor(max_workers=min(settings.ingest_max_workers, n))`; cada archivo se aísla y sus fallos se registran como `INGEST_ERROR`.
5. `PyMuPDFAdapter.extract_chunks`:
   - Perfil del documento: título (metadata o *stem* humanizado) y resumen macro de las primeras 3 páginas (≤600 chars).
   - Por página: bloques de texto; párrafos con más de 50 chars → chunk textual con `ChunkId.build(doc, root, page, idx)` y metadatos `source`, `document_name`, `document_title`, `file_hash`, `page`.
   - Imágenes embebidas: caption por cercanía vertical a bloques de texto, tema por palabras clave, contexto circundante; derivados **original**, **visión** (arista larga ≤1600 px, JPEG 80 o PNG cuando aplica) y **miniatura** (≤512 px), con hashes SHA-256.
   - Chunk visual: `content` rico + `embedding_text` canónico ≤400 chars construido por `build_visual_embedding_text`, `is_visual=True`, `section="visual"`.
6. Embeddings en micro-lotes de 250 vía `IEmbeddingService.embed_chunks` (usa `embedding_input`).
7. `QdrantAdapter.upsert` en micro-lotes de 250, con sparse BM25 opcional, payload completo e id determinista.
8. `IngestionResultDTO` con documentos procesados, chunks indexados, duplicados, fallidos y duración; `progress_callback` informa al hilo de UI.

**No implementado:** selección de política por número de páginas, checkpointing, reintentos y `force_reindex` (D-05/D-06).

## 2. Flujo de consulta textual (`buscar_manual`)

1. `detect_visual_intent(user_input)` produce señales deterministas y una decisión; si es visual y el router eligió otra herramienta, se fuerza `analizar_imagen`.
2. Router LLM (`get_orchestrator_decision`) con fail-open: ante error de dominio se elige `buscar_manual` y se registra la causa raíz (`router_timeout`, `router_unavailable`, `router_circuit_open`, ...) consumo de `LLMCallMetrics`.
3. `IEmbeddingService.embed_text(consulta)`.
4. `IVectorRepository.search` con `limit=vision_evidence_candidate_limit` (24) y `min_score=0.20`; mezcla dense+sparse por RRF, se toman los 3 primeros fragmentos (`VISUAL_INTENT_PAGE_CHUNKS`).
5. Si hay intención visual, se recolecta evidencia visual; si no, se aplica política *text-only* y no se adjuntan figuras.
6. `_build_prompt_context` recorta cada fragmento a `llm_context_max_chars_per_chunk` (900) en frontera natural y añade cabecera `FUENTE`, `PAGINA`, `DOCUMENTO`, `IMAGEN`, `IMAGE_PATHS`.
7. `ILLMEngine.generate_response(..., attach_images=False)` para búsqueda manual: el adaptador elimina cabeceras de imagen y usa el modelo *chat*, sin leer ni codificar activos.
8. `CitationRenderer` repara marcadores genéricos y citas truncadas usando el nombre de archivo de los fragmentos recuperados.
9. `OutboundResponseDTO` con texto, herramienta usada, degradación, tiempos y evidencia visual.

## 3. Flujo visual (intención visual sin imagen subida)

1. Igual enrutamiento y forzado de herramienta; embedding de la consulta y búsqueda de 24 candidatos.
2. `_collect_visual_evidence`: prioriza chunks `is_visual`; solo usa chunks de texto como *fallback* si no hay ningún chunk visual. Re-vectoriza cada chunk con `_chunk_embedding_input` (usa `embedding_text` o reconstruye la receta canónica para chunks legacy) y calcula similitud coseno.
3. Filtra por `vision_evidence_min_similarity` (0.55), resuelve rutas dentro de `extracted_images_dir`, deduplica por ruta y `image_sha256`, limita a `vision_max_images_per_turn` (3). Devuelve `VisualEvidenceDTO` con original, miniatura y derivado de visión.
4. `analyze_image(analysis_path, question)` envía el derivado más pequeño como data-URI base64; si el modelo no soporta visión → `UnsupportedVisionModelError`, degradación `vision_unsupported` y *fallback* a búsqueda textual cuando hay consulta.
5. Si no hay evidencia relevante, se degrada explícitamente a `buscar_manual` para no mostrar figuras unrelated.
6. La generación final puede adjuntar imágenes (`attach_images=True`) con el modelo de visión y el presupuesto de payload; si el servidor rechaza multimodal (400/422) se reintenta en modo texto.

## 4. Flujo con imagen subida o cámara

1. UI (`btn_upload` / `cam_input`) fija `staged_image` y muestra preview; `btn_send` construye `InboundPayloadDTO(user_input, image_path)`.
2. El orquestador clasifica la intención y, con imagen adjunta, intenta `analyze_image` directamente sobre la imagen del usuario.
3. Si falla por visión no soportada y hay texto, cae a recuperación textual con citas; si no hay texto, se mantiene la respuesta degradada.
4. La UI añade al historial el texto y una burbuja por cada evidencia con `alt_text = caption`, y actualiza la galería de originales.

## 5. Flujo de audio

1. El botón *Mic* activa un control Gradio oculto mediante JS; el archivo resultante pasa por `transcribe_audio`.
2. `pydub.AudioSegment.from_file` normaliza a 16 kHz mono y exporta WAV; si falla, se intenta transcribir el original.
3. `STTAdapter.transcribe` usa Faster-Whisper (`base`, `cpu`, `int8`, language `es`, beam 5, sin condicionamiento previo); descarta transcripciones <3 chars y lanza `HardwareDegradationError` en fallo.
4. El texto se escribe en el cuadro de entrada: **el audio no se envía como modalidad al orquestador**. `speak`/TTS no implementado.

## 6. Gestión de fuentes y purga

`ManageSourcesUseCase.list_sources` → `IVectorRepository.list_sources` (scroll paginado). `delete_source` elimina vectores por `source` y luego intenta borrar el archivo físico si está dentro de `data_root` (guardia de *path traversal*). `clear_all` borra la colección, la recrea vacía, elimina originales y purga `extracted_images_dir` con aislamiento por entrada.

## 7. Presupuestos y resiliencia

| Recurso | Límite vigente |
|---|---|
| Imágenes por turno | `vision_max_images_per_turn=3` (rango 1–8) |
| Arista larga / miniatura | 1600 px / 512 px |
| Tamaño de imagen / payload total | 1.5 MB / 4 MB |
| Calidad JPEG / divisor de tokens | 80 / 28 |
| Contexto por fragmento | 900 chars |
| Candidatos visuales / similitud mínima | 24 / 0.55 |
| Concurrencia LLM / espera de cola | 1 / 30 s |
| Timeouts router (connect/read) | 1.5 s / 10 s |
| Timeouts generación (connect/read) | 3 s / 120 s |
| Timeouts visión (connect/read) | 3 s / 45 s |
| Circuit breaker router | 3 fallos → 60 s abierto |
| Micro-lote de ingesta/upsert | 250 fragmentos |

Degradaciones observadas: router fail-open, rechazo multimodal → texto, visión no soportada → texto, sin evidencia visual → texto, STT no disponible → mensaje de error, fallo por archivo → `failed_files`.

## 8. Acuerdos vigentes de optimización multimodal (2026-12-17)

Acuerdos de diseño ratificados (sin implementación en esta iteración). Contratos esperados en [[.ai-wiki/spec-contracts-schemas]]; presupuesto RAM en [[.ai-wiki/spec-architecture-target]] §2.7.

### 8.1 Optimización del contexto previo de figuras

- **Ventana corta/cercana (vigente como objetivo):** el contexto previo de una figura se limita a `document_title`/título de sección + *caption*/pie cercano + **extracto corto del párrafo previo inmediato** cuando exista. Se elimina el contexto lejano o redundante para reducir *prefill* y latencia.
- **Trazabilidad obligatoria (no negociable):** todo chunk/evidencia visual conserva `source`, `document_title`, `page`, `file_hash`, `image_sha256` y rutas de derivados (`image_path`/original, `vision_path`, `thumb_path`) según aplique.
- **Límites vigentes se mantienen:** resolución/arista larga, tamaño máximo por imagen, payload total y máximo de imágenes por turno (`vision_max_images_per_turn`) no se amplían; cualquier exceso produce *fallback*/degradación trazable (`degraded_phase`, `error_code`, `TurnTrace`).

### 8.2 Casos de uso ampliados y tratamiento por tipo visual

| Tipo visual | Tratamiento esperado | Salida/contrato mínimo |
|---|---|---|
| **Tabla** | Preservar estructura tabular; no truncar ciegamente filas/columnas. | Markdown tabular con encabezados y filas intactas; si no cabe completo, segmentación por filas/bloques con indicador explícito, nunca ruptura de celda a mitad. |
| **Fórmula** | Representar notación matemática legible y anclar variables/unidades del contexto cercano. | LaTeX (o bloque matemático equivalente) + lista breve de variables/unidades/contexto cercano cuando exista. |
| **Gráfico explicativo** | Síntesis estructurada ligada al documento. | Qué mide, ejes/leyendas, tendencia/hallazgo principal, y referencia documental (`document_title`, `page`, `source`). |
| **Título/pie embebido en imagen (sin texto previo externo)** | Extraer título/pie/etiqueta desde contenido visual cuando no exista texto previo externo. | `image_title`/caption extraído visualmente + anclaje con metadatos de documento/página (`source`, `document_title`, `page`, `file_hash`, `image_sha256`). |
| **Imagen simple/decorativa** | Excluir de análisis profundo VLM cuando no aporte valor analítico/estructural ni datos relevantes. | Marcar como no analítica (`visual_kind=decorative`/equivalente), no enviar a VLM, no contaminar evidencia de recuperación; registrar decisión trazable. |

### 8.3 Reglas de degradación y no-regresión

- Si el contexto cercano no existe, se conserva trazabilidad mínima y se marca contexto incompleto; no se inventa texto previo.
- Si una tabla/fórmula/gráfico no puede extraerse con confianza, se degrada con mensaje/código trazable y se mantiene la referencia a la figura original.
- La exclusión de decorativas es conservadora: ante duda de valor analítico, se clasifica como analizable o se enruta a revisión por baja confianza (sin bloquear ingesta).
- Toda decisión de exclusión/inclusión visual debe ser auditable por metadatos, no por contenido sensible en logs.

### 8.4 Estado de implementación (Fases 1–4)

- **Fase 1 (mergeada):** ventana corta/cercana de contexto visual (párrafo previo inmediato + caption cercano, `MAX_SURROUNDING_CHARS=280`) en `PyMuPDFAdapter`; settings de presupuesto/ciclo de vida (`llm_heavy_model_mutual_exclusion`, `llm_model_unload_on_role_switch`, `ingest_peak_memory_budget_mb`).
- **Fase 2 (mergeada):** clasificación conservadora por tipo (`table/formula/chart/figure/decorative/unknown`) con `visual_treatment` y confianza; exclusión de decorativas de la evidencia visual profunda; `ModelLifecycleManager` (exclusión mutua por rol + liberación best-effort en cambio de rol) integrado en `LocalLLMAdapter`.
- **Fase 3 (mergeada):** representación estructurada determinista por tipo con degradación trazable (`visual_representation_type`, `visual_degraded`, `degradation_reason`): tabla Markdown best-effort local (PyMuPDF), fórmula LaTeX/variables desde contexto, gráfico como síntesis estructurada; E2E D-10 con dobles deterministas (sin Qdrant/LLM real).
- **Fase 4 (mergeada):** ruta VLM de extracción profunda desde píxeles sobre el contrato de Fase 3 (`src/domain/services/visual_enrichment.py` + wiring opcional en `IngestManualUseCase`). Solo se enriquece cuando hay `llm_engine`, el chunk visual es `table/formula/chart`, está degradado y existe `image_path`. El VLM devuelve estructura por tipo (tabla Markdown, fórmula LaTeX+variables, gráfico síntesis); ante timeout/no disponibilidad/visión no soportada/salida no parseable se conserva degradación trazable (`vlm_unavailable`, `vision_unsupported`, `vlm_output_unparseable`, `vlm_error`). La llamada de visión usa `llm_vision_read_timeout_seconds` (default 45 s) con `llm_vision_connect_timeout_seconds`.

### 8.5 Corrección de wiring y política visual (smoke 2026-12-21)

Hallazgo smoke: la reingesta de 2 PDF (`261` chunks, `119` visuales) no produjo trazas VLM porque `CompositionRoot` no inyectaba `llm_engine` en `IngestManualUseCase`; además, en `buscar_manual` la política `text_only_policy` descartó evidencia visual con `selected=0 | images_skipped=3`, causando abstención/lectura superficial de diagramas.

Contrato/política a implementar bajo TDD:
- `Settings.ingest_vlm_enrichment_enabled` (default `False`, control explícito). Si es `False`, el comportamiento determinista se preserva: `IngestManualUseCase` no llama VLM aunque reciba un motor. Si es `True` y hay `llm_engine`, `CompositionRoot` inyecta el mismo `LocalLLMAdapter` usado por orquestación; el lifecycle existente garantiza exclusión mutua y liberación en cambio de rol, y la ruta usa los timeouts de visión (45 s de lectura) con degradación trazable.
- Enriquecimiento VLM en ingesta: ruta gobernada por el contrato congelado de [[.ai-wiki/spec-contracts-schemas]] §10.7 (v1.1.0). La elegibilidad depende solo de tipo analítico, flag, motor y artefacto canónico; `visual_degraded`/`surrounding_text_context` son telemetría, no compuerta. Se excluyen `decorative`, chunks no visuales, artefactos inexistentes y chunks ya enriquecidos con la versión vigente. Toda llamada emite log estructurado Zero-Log con `kind`, `action=(enriched|degraded)`, `reason` y `elapsed_ms`; `VISUAL_ENRICHMENT_SUMMARY` agrega omisiones y degradaciones por motivo cerrado, sin paths, prompts ni contenido.
- En consulta: `buscar_manual` mantiene `generate_response(attach_images=False)` por defecto, pero si entre los candidatos hay chunks visuales analíticos (`is_visual=True`, `visual_kind != decorative`) con baja densidad textual o `visual_degraded=True`, se habilita `_collect_visual_evidence` y se incluye evidencia visual (respetando `vision_max_images_per_turn`, resolución/payload, deduplicación y exclusión de decorativas). La síntesis puede conservarse en texto; la evidencia visual se entrega a la UI como trazabilidad. Ante fallo VLM se degrada con `reason` trazable sin abstener por política.
- D-10 se extiende con dobles deterministas: (a) CompositionRoot inyecta/omite `llm_engine` según flag; (b) ingesta enriquece figuras degradadas; (c) `buscar_manual` escala a evidencia visual ante chunk visual degradado/baja densidad y no lo hace en el caso puramente textual.
- **Modelo oficial de visión:** `qwen2.5-vl-7b-instruct` (`Qwen2.5 VL 7B Instruct - Q4_K_M`, `n_ctx=8192`, concurrencia 1, Flash Attention ON, `Max Concurrent Predictions=1`) configurado en `.env`; `llm_model_chat=qwen3-14b`; exclusión mutua activa y cambio de rol con liberación best-effort.

### 8.6 Revisión arquitectónica de enriquecimiento (v1.0.0)

Se corrige la omisión opaca detectada en la revisión: el estado preliminar del extractor (`visual_degraded`) y la heuristicidad del contexto no deben decidir la activación VLM. La decisión se traslada al servicio puro `visual_enrichment_policy.py`; el caso de uso de ingesta conserva únicamente la compuerta de configuración/motor y la validación de existencia del artefacto. La resolución canónica prioriza el derivado de visión (`vision_path`/`vision_paths`) sobre el original (`image_path`/`image_paths`) y descarta miniaturas. La taxonomía de omisiones y degradaciones se publica agregada en el resumen de enriquecimiento. Reingesta e invalidación por cambio de flag/modelo/versión de política, con aislamiento MaaS por tenant `multidomian_rag`, según §10.7.

**Evidencia TDD de la revisión:** RED en `tests/unit/domain/test_visual_enrichment_policy.py` (import del servicio puro ausente) y en `tests/unit/application/test_ingest_manual.py` (chunk analítico no degradado omitido, `image_path` elegido sobre `vision_path`, resumen sin taxonomía). GREEN con `visual_enrichment_policy.py` + consumo en `IngestManualUseCase`. REFACTOR con sufijos de artefacto unificados en `src/domain/models/visual.py` (`ALLOWED_VISUAL_ASSET_SUFFIXES`) y reutilizados por orquestación y adaptador LLM. Ver [[.ai-wiki/spec-testing-quality]] §7.

### 8.7 Estado de servicio y precondición de ingesta (v1.0.0 cierre)

- La UI "Estado de servicio" expone disponibilidad independiente de roles `texto` y `visión` mediante `ILLMEngine.check_role_availability()`; la consulta es pasiva (`GET /models`, sin inferencia, sin cambio de rol, sin carga pesada).
- Si `INGEST_VLM_ENRICHMENT_ENABLED=true`, la ingesta ejecuta preflight antes de extraer: ambos roles deben estar disponibles. Si falta un rol o la verificación falla, se bloquea con `LLMInferenceError` explícito y seguro; no se indexan chunks ni se ejecuta enriquecimiento parcial.
- Si el enriquecimiento VLM está desactivado, la ingesta conserva el flujo determinista y no realiza preflight de roles.
- Taxonomía cerrada: disponibilidad por `RoleAvailabilityReason`; preflight de ingesta registra solo `INGEST_PREFLIGHT | action=blocked | reason=role_check_failed|roles_unavailable | text=<reason> | vision=<reason>`. Sin endpoints, rutas, secretos ni trazas del proveedor.
- Contención/coherencia (v1.0.0): con VLM habilitado la ingesta usa 1 worker efectivo para evitar contención sobre el semáforo LLM serial; fallos VLM sostenidos (`vlm_unavailable`/`vlm_timeout`/`vision_unsupported` consecutivos) abortan la ingesta fail-fast (sin persistencia parcial). La cola de inferencia (`llm_queue_timeout_seconds`) permanece >= timeout de lectura de visión.

### 8.8 Caché determinista de enriquecimiento visual (Fase 1, v1.0.0)

- Antes de llamar al VLM para un visual elegible, `IngestManualUseCase` consulta `IVisualEnrichmentCache` con clave determinista (tenant + sha256 del artefacto canónico + versión de política + versión de transformación + tipo visual).
- Hit: reutiliza la representación no degradada y cuenta `cache_hit`; no invoca VLM. Miss: invoca VLM; solo persiste en caché si la representación es no degradada; si es degradada/no determinista, no se almacena (`cache_store_skipped_degraded`).
- Fallos de caché (lectura/escritura): degradación segura a miss/no-store con log controlado; la ingesta continúa.
- Mantiene preflight de roles, cap de 1 worker con VLM habilitado, exclusión mutua de modelos y abort fail-fast por indisponibilidad sostenida. La caché no enmascara fallos críticos de inferencia.
- Aislamiento por tenant: la clave incluye `tenant_id`; no hay reutilización cruzada.

### 8.9 Estabilización P0: corte temprano de lote y ahorro auditable (v1.0.0)

- La racha de indisponibilidad VLM es **única por inquilino y lote** (no por documento) y se actualiza **solo** con resultados de inferencia efectiva: los hits de caché son neutrales (ni la reinician ni la agravan). Así se evita quemar ventanas de espera en piezas no cacheadas tras una indisponibilidad sostenida.
- Antes de cada llamada VLM se consulta la guarda (`check_before_inference`). Al alcanzar el umbral de racha, la ingesta aborta fail-fast con `LLMInferenceError` seguro, cancela el resto del lote y **no persiste ningún lote parcialmente enriquecido**; el alcance del aborto es el lote completo, no un solo archivo.
- Se emite **un único** `VISUAL_ENRICHMENT_SUMMARY` agregado por ejecución, incluso en la ruta de aborto (`action=aborted`), distinguiendo `reused` (reutilización), `inferred` (inferencia VLM efectiva), `degraded` (fallos/estados degradados, nunca contados como enriquecimiento), `vlm_calls`, latencias acumuladas (`reuse_ms`, `inference_ms`, `degraded_ms`) y ahorro estimado (`reuse_saved_ms`).
- Cada traza `VISUAL_ENRICHMENT` incluye `source=cache|vlm` para auditar la resolución de cada activo sin exponer datos sensibles.
- Aislamiento por `tenant_id` tanto en caché como en guarda y telemetría; sin contaminación cruzada de rachas ni estados.

### 8.10 Fase 2 (P1): contención adaptativa, cuadratura y ventanas acotadas (v1.0.0)

- **Contención adaptativa:** antes de abrir una ventana de espera VLM sobre un activo no cacheado, se consulta `VisualEnrichmentPacer.acquire`. El enfriamiento se calcula a partir del incremento de la última inferencia efectiva sobre el promedio móvil de inferencias efectivas del mismo inquilino (reutilizaciones y degradados excluidos), es controlado y acotado por espera individual y presupuesto agregado por lote, y **no reemplaza** el aborto global `scope=batch` de `VisualEnrichmentGuard` ante indisponibilidad sostenida.
- **Orden de compuertas:** `plan` → guarda (`check_before_inference`, fail-fast antes de cualquier espera) → caché (reutilización nunca activa ni sufre enfriamiento) → enfriamiento (solo en miss) → inferencia → guarda (`record_outcome`) → pacer (`record_effective_inference` solo si no degradado) → telemetría.
- **Cuadratura:** el resumen único `VISUAL_ENRICHMENT_SUMMARY` publica `accounting=square|mismatch` y `unaccounted`, auditando `eligible == reused + inferred + degraded + eligible_omitted + aborted_pending` y `chunks == eligible + omitted - eligible_omitted`. Se elimina el doble conteo de chunks elegibles con artefacto ausente o error inesperado (discrepancia menor detectada tras P0).
- **Trazabilidad de contención:** `cooldown_events`, `cooldown_ms` (duración agregada), `cooldown_reasons` y `cooldown_budget_exhausted`, con taxonomía cerrada y Zero-Log; traza por activo `source=cache|vlm` y `action=cooldown` sin rutas, hashes, prompts ni identificadores.
- **Ventanas acotadas/reanudables (SAD-02 §5.3/§5.7):** los archivos del lote se procesan en ventanas de tamaño `ingestion_batch_size_extended`, con persistencia diferida hasta que **todas** las ventanas concluyen sin aborto (sin índice parcialmente enriquecido). La reingesta reanuda sin re-enriquecimiento innecesario gracias a la caché determinista por inquilino y a la deduplicación por hash; los estados degradados nunca se cachean ni se persisten como enriquecidos.
- **Aislamiento:** rachas, promedios móviles, presupuestos de enfriamiento, caché y telemetría particionados estrictamente por `tenant_id`.


### 8.11 Fase 2 (P2): resiliencia real, identidad, unicidad y continuidad por ventanas (v1.0.0)

- **Recalibración y diagnóstico de salud:** el pacer trabaja a escala de decenas de segundos frente a latencias reales (33–43 s y caídas al techo `llm_vision_read_timeout_seconds=45 s`). El resumen distingue `baseline=insufficient|ready` y motivos cerrados `latency_trend_elevated` / `abrupt_engine_drop` / `cooldown_budget_exhausted`. Coherencia de presupuestos: `queue_timeout >= vision_read_timeout >= max_cooldown_ms/1000`, exclusión mutua de modelos pesados, 1 worker VLM y preflight pasivo de roles intactos.
- **Admisión temprana y unicidad:** dentro de cada ventana, antes de abrir turnos de inferencia, `VisualEnrichmentAdmission` colapsa derivados equivalentes por identidad canónica `(tenant_id, asset_sha256, policy_version, transform_version, visual_kind)` y garantiza **un único envío** por pieza única por ventana; la reutilización de caché y el colapso de duplicados son neutrales para rachas y promedios móviles. Reingestas forzadas/anulaciones explícitas se registran como `policy_override`, invalidando reutilización sin persistir degradados.
- **Checkpoints por ventana:** los archivos se procesan en ventanas de `ingestion_batch_size_extended`. Al cerrar una ventana **sin degradados ni aborto**, se persisten sus chunks (embed + upsert en micro-lotes) y se registra un `VisualEnrichmentCheckpoint` inmutable; si una ventana contiene cualquier degradado se pone en cuarentena (`windows_quarantined`) y no se consolida, conservando los checkpoints de ventanas previas. El aborto `scope=batch` por indisponibilidad sostenida sigue propagándose y solo descarta la ventana activa y las posteriores, evitando perder documentos completos ya confirmados y preservando `accounting=square`.
- **Higiene de artefactos:** tras aborto o cuarentena, se eliminan únicamente derivados huérfanos de las ventanas no consolidadas bajo `extracted_images_dir` (verificación estricta de raíz, sin tocar originales ni derivados confirmados), con contadores cerrados `artifacts_cleaned` y `artifact_cleanup_failures`.
- **Correlación opaca y diagnóstico opt-in:** `run_id` opaco en el resumen único; `window_id` y línea `VISUAL_ENRICHMENT_DIAG` con conteos de unicidad/envíos únicamente cuando `ingest_diagnostics_enabled=True` (desarrollo/pruebas). Salida normal sin rutas, hashes crudos, prompts, endpoints, IDs de modelo ni contenido documental.
