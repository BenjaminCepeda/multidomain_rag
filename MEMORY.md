# MEMORY.md · Memoria transaccional del proyecto

Bitácora de estado, decisiones y pendientes. Fuente documental: `.ai-wiki/` (índice en [[.ai-wiki/00-spec-matrix]]). Idioma de conversación: español; ramas/commits/PR: inglés.

---

## 1. Estado del proyecto (2026-12-24)

| Campo | Valor |
|---|---|
| Rama de trabajo | `feat/phase4-stabilization-impl` (creada desde `develop` @ `61b8c50`, merge PR #66 con la Entrega A docs-only) |
| Propósito de la rama | Entrega B: implementación TDD de SAD-16, SAD-17 y SAD-18 + validación funcional acotada sobre `data/smoke_test` |
| Base de código | `develop` @ `61b8c50` (Entrega A registrada; línea base P3.C @ `6018278` en código, P3.D revertido) |
| Wiki | 18 nodos en `.ai-wiki/` (SAD-09…SAD-14, SAD-16…SAD-18 activadas; SAD-15 **Revertida** en [[.ai-wiki/00-spec-matrix]] sin nodo propio); 0 colgantes; 0 aislados; ciclos por diseño (wikilinks bidireccionales) |
| Grafo `maas` | tenant `multidomian_rag`, DB `~/.local/share/maas/maas.db`, sincronizado (18 nodos, 0 colgantes, 0 aislados; ciclos por wikilinks bidireccionales) |
| Compuertas | `ruff` ✅ · `format` ✅ (160 archivos) · `mypy` ✅ (75 fuentes) · `pytest` ✅ (454/454, 87.01%) · `just gate` ✅ |
| Pruebas | 454/454 pasan (66 nuevas frente a la línea base 388: SAD-16 cierre/retención/Zero-Log, SAD-17 exenciones/diferenciación, SAD-18 gate pasivo/degradación no destructiva y regresiones); cobertura 87.01% >= 80% |
| PR | PRs previos mergeados (#53–#66, incl. P2, P2.1, P3.A, P3.B, P3.C, P3.D, su reverso y Entrega A docs-only). PR de esta rama (`feat/phase4-stabilization-impl`) lo crea/fusiona el Arquitecto; `AGENTS.md` §5 fija plantilla exacta de entrega en Inglés |

---

## 2. Bitácora transaccional

| Fecha | Acción | Resultado |
|---|---|---|
| 2026-12-17 | Verificación obligatoria previa: `MEMORY.md` ausente, `.ai-wiki/` vacía, `maas query list` = 0 nodos | Confirmado estado inicial |
| 2026-12-17 | Confirmación de rama: se estaba en `develop`; creación de `docs/legacy-architecture-baseline` desde `develop` | Gitflow cumplido |
| 2026-12-17 | Ejecución de las cuatro compuertas antes de cualquier cambio | `ruff`/`format`/`mypy` verdes; `pytest` rojo por `--cov-fail-under=80` (69.35%) |
| 2026-12-17 | Escalado al Arquitecto ante tensión entre "solo documentación" y "superar compuertas" | Decisión: documentar la brecha; no añadir pruebas, no bajar umbral, no tocar lógica |
| 2026-12-17 | Inspección de domino, aplicación, infraestructura, presentación, configuración y tests | Línea base capturada en `.ai-wiki/spec-legacy-baseline.md` |
| 2026-12-17 | Migración de `multidomain_rag.spec.md` a `.ai-wiki/spec-architecture-target.md` con banner de advertencia | Markdown centralizado en la wiki |
| 2026-12-17 | Creación de 8 nodos SAD + matriz; wikilinks cruzados y anclas `Spec anchor` en 28 módulos | Trazabilidad código ↔ especificación |
| 2026-12-17 | `maas sync .ai-wiki`: 9 nodos, 50 enlaces, sin colgantes ni aislados | Grafo sincronizado |
| 2026-12-17 | Actualización de `README.md` y creación de `MEMORY.md` | Documentación para humanos y memoria alineadas |

---

| 2026-12-17 | Cierre D-01 en `feat/test-coverage-80`: 30 pruebas nuevas en 7 archivos (composición, presenter, STT, device factory, embedding, Qdrant, web app) | 177/177 pruebas, cobertura 83.09%, compuertas verdes |
| 2026-12-17 | Especificación SAD multimodal en `docs/multimodal-spec-32gb` (solo `.ai-wiki/` + `MEMORY.md` + sync `maas`; sin `src/`/`tests/`) | Acuerdos registrados: 2 modelos chat/visión con exclusión mutua (32 GB RAM), contexto visual corto, tipos visuales ampliados, contratos esperados y trazabilidad |
| 2026-12-17 | Fase 1 multimodal en `feat/multimodal-phase1-context-window` (TDD) | Contexto visual acotado a ventana corta/cercana (párrafo previo inmediato + caption cercano, máx 280 chars) en `PyMuPDFAdapter`; config `llm_heavy_model_mutual_exclusion`/`llm_model_unload_on_role_switch`/`ingest_peak_memory_budget_mb` en `Settings`; 4 pruebas nuevas (3 unit + 1 integración acotada); 181/181, 82.98% |
| 2026-12-17 | Fase 2 multimodal en `feat/multimodal-phase2-visual-lifecycle` (TDD) | `VisualKind/VisualTreatment/VisualClassification` + clasificador conservador (tabla/fórmula/gráfico/decorativa/unknown); metadatos `visual_kind/treatment/confidence/reason` y etiqueta por tipo en extracción; exclusión de decorativas en evidencia visual; `ModelLifecycleManager` con exclusión mutua de roles y liberación best-effort en cambio de rol, integrado en `LocalLLMAdapter`; 10 pruebas nuevas; 191/191, 83.48% |
| 2026-12-17 | Fase 3 multimodal en `feat/multimodal-phase3-structured-extraction` (TDD) | Representación estructurada determinista por tipo (tabla Markdown best-effort con PyMuPDF, fórmula LaTeX/variables desde contexto, gráfico síntesis estructurada) con degradación trazable (`degradation_reason`/`visual_degraded`); metadatos de representación en chunks; E2E integración ingesta→orquestación visual con dobles deterministas (sin Qdrant/LLM real); 7 pruebas nuevas; 198/198, 83.04% |
| 2026-12-17 | Fase 4 multimodal en `feat/multimodal-phase4-vision-pixel-extraction` (TDD) | Default `llm_model_vision` actualizado a `qwen2.5-vl-7b-instruct` (oficial LM Studio, Q4_K_M, 6.04 GB, `n_ctx=8192`, concurrencia 1, Flash Attention ON) manteniendo exclusión mutua/budget 512 MB; ruta VLM de enriquecimiento pixel sobre contrato Fase 3 (`visual_enrichment` + wiring opcional en `IngestManualUseCase`) solo para `table/formula/chart` degradados con `image_path`; degradación trazable (`vlm_unavailable`/`vision_unsupported`/`vlm_output_unparseable`/`vlm_error`); visión usa `llm_vision_read_timeout_seconds` (45s) confirmado en adaptador; E2E D-10 con doble VLM determinista; 9 pruebas nuevas; 207/207, 82.24% |
| 2026-12-21 | Corrección smoke multimodal en `fix/multimodal-vlm-wiring-query-policy` (TDD) | `Settings.ingest_vlm_enrichment_enabled` (default `False`) controla wiring de `llm_engine` en `CompositionRoot`; `IngestManualUseCase` enriquece también `figure/unknown` con tratamiento `VLM_DEEP_ANALYSIS` y contexto insuficiente, excluye decorativas y emite logs Zero-Log agregados (`VISUAL_ENRICHMENT`, `VISUAL_ENRICHMENT_SUMMARY`); `OrchestrateAgentUseCase` escala a evidencia visual en `buscar_manual` ante chunks visuales analíticos degradados sin activar imágenes en síntesis; `.ai-wiki`/`maas`/`README` sincronizados; 215/215, 82.47% |

| 2026-12-21 | Revisión arquitectónica v1.0.0 en `fix/multimodal-vlm-wiring-query-policy` (RED→GREEN→REFACTOR) | Contrato congelado en [[.ai-wiki/spec-contracts-schemas]] §10.7 y [[.ai-wiki/spec-multimodal-flows]] §8.6: `visual_enrichment_policy.py` decide elegibilidad sin consultar `visual_degraded`/contexto; artefacto canónico `vision_path`→`vision_paths`→`image_path`→`image_paths` (miniaturas excluidas); taxonomía cerrada agregada en `VISUAL_ENRICHMENT_SUMMARY`; versión `1.1.0` como criterio de reingesta/invalidación; sufijos visuales unificados en dominio; 12 pruebas nuevas; 227/227, 83.34% |

| 2026-12-21 | Cierre v1.0.0 en `fix/service-status-role-precheck` (TDD) | Estado de servicio expone disponibilidad independiente texto/visión por `GET /models` pasivo (sin inferencia/cambio de rol); `IngestManualUseCase` bloquea fail-fast cuando VLM habilitado y falta rol/precheck falla (evita corpus parcialmente enriquecido); `llm_queue_timeout_seconds` default 60s >= `llm_vision_read_timeout_seconds` 45s; taxonomía cerrada (`RoleAvailabilityReason`, `INGEST_PREFLIGHT`); UI sin rutas/secretos/trazas; 237/237, 83.21% |

| 2026-12-21 | Contención VLM en `fix/vlm-ingest-timeout-contention` (TDD) | Evaluación controlada sobre corpus `data/smoke_test` (2 PDFs, 119 piezas visuales): con VLM habilitado y fallos sostenidos se observó contención (max_active=2 con 4 workers) y corrida prolongada sin abort. Se fija cap a 1 worker efectivo cuando VLM habilitado y abort fail-fast ante `vlm_unavailable`/`vlm_timeout`/`vision_unsupported` consecutivos (sin persistencia parcial). Resultado: 4 llamadas VLM, max_active=1, abort seguro en ~4.35s (simulado). Preflight/estado dual preservados. |

| 2026-12-22 | Fase 1 caché visual en `feat/visual-enrichment-cache` (TDD) | Nuevo puerto auxiliar `IVisualEnrichmentCache` + `InMemoryVisualEnrichmentCache` (dominio puro, sin cambios en `CompositionRoot` ni en puertos existentes). Clave: tenant + sha256 de activo derivado + `VLM_ENRICHMENT_POLICY_VERSION` + `VISUAL_TRANSFORM_VERSION` + tipo visual. Solo se cachean representaciones no degradadas; fallos de caché → miss con log cerrado. Empírico `data/smoke_test` (261 chunks, 119 elegibles, VLM stub): corrida 1 hits=61/misses=58/vlm_calls=58/3.77s/degraded=1, corrida 2 hits=118/misses=1/vlm_calls=59/3.81s (reintento del degradado, no cacheado) frente a 119 llamadas por corrida sin caché; preflight y corte temprano intactos. |

| 2026-12-22 | Estabilización P0 en `fix/visual-enrichment-p0-stabilization` (TDD, SAD-09) | `VisualEnrichmentGuard` (racha por inquilino/lote, reutilización neutral, `check_before_inference`) y `VisualEnrichmentTelemetry` (resumen único `completed|aborted`, `reused`/`inferred`/`degraded`, `reuse_saved_ms` con referencia latencial por tenant). Comparativa `data/smoke_test`: degradado 80% caché pasó de sin aborto / 16 timeouts / `upserts=2` a aborto de lote / 2 timeouts / `upserts=0`; frío `reused=61`/`inferred=57`/`reuse_saved_ms=1252.4`, caliente `reused=118`/`inferred=0`/`reuse_saved_ms=2422.8`. 264/264, 84.19%. |

| 2026-12-22 | Fase 2 (P1) en `feat/adaptive-visual-enrichment-p1` (TDD, SAD-10): `VisualEnrichmentPacer` (promedio móvil por tenant solo de inferencias efectivas; espera controlada acotada a `max_ms` y presupuesto por lote; `sleeper` inyectable), cuadratura `accounting=square|mismatch` con `aborted_pending` y motivos/duración de enfriamiento en telemetría cerrada, y ventanas acotadas por `ingestion_batch_size_extended` con persistencia diferida. `AGENTS.md` §5 actualizado con plantilla exacta de PR. Evaluación comparativa `data/smoke_test` P0 vs P1: `ramp` P0 abortó (2 degradados, 8 llamadas, 0 upserts) vs P1 `completed` (5 enfriamientos / 5731.1 ms, 57 inferencias + 61 reutilizaciones, 1 degradado, 261 chunks persistidos); `degraded` P1 aborta `scope=batch` con `cooldown_events=0`, `aborted_pending=1`, `accounting=square`, `upserts=0`; `healthy` y `resume` sin regresión (0 enfriamientos, reanudación 118 hits / 0 inferencias). 277/277, 84.56%. |

| 2026-12-22 | Fase 2 (P2) en `feat/phase2-p2-resilience-identity-windows` (TDD, SAD-11): recalibración a escala real 33–45 s (`ratio=1.10`, `min_increase_ms=3000`, `base_ms=8000`, `max_ms=20000`, `budget_ms=60000`) con `baseline=insufficient|ready` y `abrupt_engine_drop` sin contaminar el promedio móvil; `VisualEnrichmentAdmission` con envío único, colapso de duplicados antes de inferir y `policy_override`; `VisualEnrichmentCheckpoint` y `_commit_window` atómicos por ventana con cuarentena de degradados; `plan_artifact_cleanup` con `exclude` para higiene de derivados sin tocar ventanas confirmadas; `run_id` opaco y `VISUAL_ENRICHMENT_DIAG` opt-in. Comparativa controlada P1 vs P2 (reloj virtual a escala 33–45 s sobre `data/smoke_test`): `ramp_33_45` y `ramp_recoverable` P1 abortan (4 inferencias, 2 degradados, 0 enfriamientos, 0 chunks) frente a P2 `completed` (55–56 inferencias, 61 reutilizaciones, 3/2 enfriamientos, 7/3 enfriamientos, 261 chunks, cuarentena de ventana degradada, `dispatch_unique=vlm_calls=58`); `checkpoint_continuity` P2 conserva 1 checkpoint / 95 chunks vs P1 0; `dedup_collapse` P2 1 llamada vs P1 6; `artifact_cleanup` P2 elimina el huérfano vs P1 lo deja en disco. 292/292, 85.17%. |
| 2026-12-22 | P2.1 en `fix/p2-1-observability-transport-config` (TDD, SAD-11 §5): `INGEST_CONFIG` explicita `configured=2`/`effective=1`/`source=vlm_serial_guard` sin retirar el guardrail VLM; `LLMCallMetrics` publica `role_activation_seconds`/`transport_seconds` junto a `queue_wait_seconds` y el resumen acumula `queue_ms`/`role_ms`/`transport_ms`/`checkpoint_ms` con `accounting=square` intacto; `_commit_window` mide consolidación y publica `requested`/`persist_ms`/`emit_ms`; presupuestos alineados al bloque vigente (visión 120 s, cola 120 s, texto/generación 300 s) con `effective_generation_read_timeout_seconds` y defaults 120/120/300. Evidencia: `INGEST_CONFIG | max_workers=1 | configured=2 | effective=1 | source=vlm_serial_guard | vlm_enabled=true`; llamada VLM `vlm_ms=1000.0 | queue_ms=200.0 | role_ms=300.0 | transport_ms=400.0 | residual_ms=100.0`; resumen `queue_ms=400.0 | role_ms=600.0 | transport_ms=800.0 | checkpoint_ms=0.5 | accounting=square | unaccounted=0`. 308/308, 85.44%. |
| 2026-12-23 | Fase P3.A en `feat/phase3-p3a-hierarchical-persistence` (TDD, SAD-12): modelo jerárquico puro (cabecera de ejecución → intento/ventana → sub-lote → unidad) con identidad determinista por contenido, libro de madurez cerrado (`plain|enriched|reused|degraded|pending`), estados de compromiso (`staged|committed|failed|quarantined`) y ventana (`open|committed|partial|quarantined`), digest por registro, plan de reanudación por intento y verificación de integridad; puertos segregados `IManifestLifecycle`/`ICheckpointRegistry`/`IManifestIntegrityVerifier`; almacén durable por tenant con cabecera atómica (tmp+fsync+replace+fsync de directorio) y eventos `O_APPEND`+fsync tolerantes a cola parcial de caída; ingesta con identidad de corrida por contenido, carga/verificación del manifiesto, filtrado de unidades comprometidas antes de enriquecer, persistencia atómica por sub-lote, fallo acotado sin abortar el documento, cuarentena de ventana aislada y reanudación determinista; métricas separadas `extract_base_s`/`enrich_s`/`reindex_s`/`checkpoint_s` y `unaccounted` normalizado a flotante. Verificación con dobles deterministas: 344/344, 85.92%. |
| 2026-12-23 | Fase P3.B en `feat/phase3-p3b-decoupled-visual-lane` (TDD, SAD-13): taxonomía cerrada de madurez visual para consulta (`consolidated|pending|deferred|quarantined|not_applicable`) y cobertura agregada por fragmento/documento (`complete|partial|not_applicable`); tres puertos segregados (`IPendingVisualSelector`, `IVisualStatePromoter`, `IVisualCoverageReader`); ingesta base diferida opt-in sin VLM, sin preflight de visión y sin cap serial de workers, persistente con estados pendientes; caso de uso diferido reentrante que selecciona pendientes por tenant, respeta guardia serial y pacer, re-indexa solo unidades modificadas, promueve estado tras el upsert, repara comprometidos sin VLM y registra sub-lotes en el manifiesto P3.A; Qdrant con payload `tenant_id`/estado, selección filtrada, promoción verificada por tenant y deduplicación por hash sin reutilización cruzada; QA propaga cobertura parcial al prompt y al DTO sin invocar visión en `buscar_manual`. 366/366, 85.96%. |
| 2026-12-23 | Fase P3.C en `feat/phase3-p3c-contention-diagnostics` (TDD, SAD-14): modelo cerrado de contención (`visual_sample|pause_applied|budget_exhausted|deferred_degradation`) con invariantes dimensionales (bytes/píxeles de imagen correlacionados, payload >= imagen, tokens y contexto no negativos), clasificación prioritaria `nominal|elevated|degraded|budget_exhausted` y ledger en memoria por tenant; puertos segregados `IVisualLatencyRecorder`/`IContentionStateReader`; carril diferido alimenta al pacer con inferencias efectivas y degradadas, registra pausa/agotamiento/degradación con dimensiones, corta el pase al agotar presupuesto (sin reintentos ciegos) y publica desglose cola/rol/transporte/inferencia/pausa/persistencia con formato uniforme; diagnóstico durable JSONL por tenant bajo `processed_files_path` con relectura tras reinicio, cola parcial tolerada y Zero-Log. Verificada ausencia de bases locales residuales de MaaS. 388/388, 86.44%. |
| 2026-12-23 | **Reverso de P3.D** en `revert/phase3-p3d-template-logo-filter` (Gitflow, sin reescribir historia): `git revert -m 1 78b6e18` restaura íntegramente el árbol a P3.C (`6018278`). Motivo: en vivo con `CONVENTIONAL WWT (CAS)` (`2. AWTT_partim NBS_Rousseau_WSP 2026_1-30.pdf`) el filtro reportó `template_groups=0`, `discarded_template=0` y `discarded_deduplicated=0`, sin eliminar el logo institucional repetido; además se observó degradación de latencia/ingesta y `LLMInferenceError` por timeout ~120 s en `phase=vision`. Revertidos `visual_template_filter.py`, `orchestrate_agent.py`, `pymupdf_adapter.py`, `settings.py`, pruebas P3.D, `.ai-wiki/spec-phase3-p3d-template-logo.md` (eliminada), `.ai-wiki/00-spec-matrix.md` y `MEMORY.md`; SAD-15 marcada **Revertida** y `maas` resincronizado. Pendiente aislado: *role switch* síncrono a `qwen2.5-vl-7b-instruct` y deduplicación real de la galería visual. 388/388, 86.44%. |
| 2026-12-23 | **Entrega A (solo especificación)** en `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1`: SAD-16 (integridad de cierre, cuarentena y retención condicionada al compromiso durable, taxonomía cerrada `committed|partial|quarantined|aborted`, bloqueo de purga con ventanas no comprometidas y trazabilidad de reentrada por generación), SAD-17 (intenciones `meta`/`availability`/`capabilities` exentas de recuperación, separación contractual entre `evidence_absent` y causas de enrutador/recuperación, y gobernanza de presupuestos sin cambios por defecto) y SAD-18 (verificación pasiva de residencia/presupuesto antes de activar rol visual, degradación no destructiva `defer`/`controlled_reject`/`traceable_degradation`, concurrencia 1 y exclusión mutua preservadas). Sin tocar código ni pruebas; anclas previstas registradas en la matriz y TDD diferido a la Entrega B. `just gate` ✅; `maas sync` ✅ 18 nodos. |

| 2026-12-24 | **Entrega B (implementación TDD)** en `feat/phase4-stabilization-impl` desde `develop` @ `61b8c50`: SAD-16 (`ingest_completion.py`, cierre ligado a compromiso durable e integridad, taxonomía `committed|partial|quarantined|aborted`, purga solo en `committed`, retención en ventanas abiertas/parciales/cuarentenadas, protección de chunks confirmados, `retry_of` validado contra índices históricos y `source=opaque` en `INGEST_EXTRACT`/`INGEST_SKIP`/`INGEST_ERROR`); SAD-17 (`query_intent.py`, exención `meta|availability|capabilities` con prioridad visual, `evidence_state`/`degradation_code`/`degraded_phase`/`exempt_category` en DTO y `TurnTrace`, mensajes diferenciados frente a `evidence_absent` y presupuestos intactos); SAD-18 (`vision_readiness.py` + puerto segregado `IVisionReadinessProvider`, `DEFAULT_VISION_ROLE_ESTIMATED_MB=512`, gate pasivo `GET /models` en `LocalLLMAdapter` antes de `_activate`, `VisionReadinessError`, outcomes `defer|controlled_reject|traceable_degradation`, `precheck_seconds`/`fallback_seconds` y `readiness_provider=llm` en `CompositionRoot`). Validación funcional secuencial sobre `data/smoke_test` (páginas ≤2, sin inferencia VLM/LLM real ni reingestas masivas): committed 2 PDFs/12 chunks/7 derivados reales/`durable_terminal_state=completed`; abort con `artifacts_retained=10` y centinela preservado; exenciones 0 router/embedding calls; `router_timeout` → `unknown_degraded` con mensaje distinto de `evidence_absent`; `defer`/`controlled_reject`/`traceable_degradation` con `post_calls=0` y sin role switch; auditoría Zero-Log 71 registros, `forbidden_hits=[]`, `raw_sha256_hits=0`. Compuertas: `ruff` ✅, `format` ✅ (160), `mypy` ✅ (75), `pytest` ✅ 454/454 (87.01%), `just gate` ✅. |

## 3. Hallazgos del levantamiento

1. **Arquitectura real:** hexagonal en gran medida; el dominio no importa otras capas, pero los casos de uso importan `Settings` y `QdrantAdapter` importa el adaptador de embeddings (deuda D-08).
2. **Contratos vigentes:** 5 puertos, 8 objetos de valor, 5 DTOs y una jerarquía de 5 errores de dominio; contrato LLM OpenAI-compatible con `json_schema` estricto para el router; colección Qdrant híbrida dense+sparse (detalle en [[.ai-wiki/spec-contracts-schemas]]).
3. **Multimodalidad vigente:** pipeline de ingesta visual con derivados y receta canónica de embedding; orquestación con intención visual determinista, evidencia re-puntuada y fallbacks; audio limitado a transcripción que rellena texto.
4. **SAD objetivo desactualizada:** sus secciones 8–9 afirman "sin pruebas", `requirements.txt` y `os.getenv` generalizado; la realidad es `uv`, 147 pruebas y `Settings` centralizado (salvo 3 excepciones). Se conserva con banner; no se reescribió su contenido.
5. **Brecha de cobertura:** los módulos sin cubrir son principalmente `web_app.py`, `qdrant_adapter.py`, `stt_adapter.py`, `embedding_adapter.py`, `composition/root.py`, `device_factory.py` y `ui_state_presenter.py`.
6. **Deuda funcional alta:** `min_score` ignorado en búsqueda, `exists_by_id` inerte, sparse query con texto vacío, selector de políticas inerte y ausencia de pruebas de integración/CI.
7. **Estación local:** LM Studio en `/v1`, Qdrant con fallback local `.qdrant_data`, caché HF de ~4.3 GB, ffmpeg externo para pydub, CPU fallback y concurrencia LLM=1.

---

## 4. Decisiones arquitectónicas observadas (no propuestas)

- Inferencia local-first por HTTP; Qdrant como único almacén con fallback local; búsqueda híbrida con RRF.
- Identidad determinista (UUID5 + SHA-256 enmascarado); router fail-open con circuit breaker; intención visual determinista con prioridad sobre el LLM.
- Receta canónica separada para embeddings visuales; derivados visuales generados en ingesta; compuerta `attach_images` y presupuestos duros de payload.
- Telemetría Zero-Log por turno; reparación determinista de citas; `Settings` + `CompositionRoot` como fuente y constructor único.

Registro completo: [[.ai-wiki/spec-adr-observed]].

---

## 5. Decisiones tomadas en esta iteración

1. **No modificar comportamiento:** la rama es de levantamiento; solo se añadieron comentarios `Spec anchor` y documentación.
2. **Centralizar Markdown:** la SAD raíz se migró a `.ai-wiki/`; fuera de la wiki quedan `README.md` y `AGENTS.md`.
3. **Cobertura:** escalado al Arquitecto y decisión de documentar D-01 sin cambiar código, pruebas ni umbrales.
4. **Wikilinks:** se usan IDs con prefijo `.ai-wiki/` porque `maas sync .ai-wiki` genera nodos con ese prefijo. Los enlaces en ambos sentidos producen ciclos reportados por `maas check`; se aceptan como consecuencia de la bidireccionalidad exigida.

---

## 6. Pendientes técnicos (priorizados)

| Orden | Pendiente | Referencia |
|---|---|---|
| 1 | **Cerrado D-01** (83.09%); D-10 parcialmente cubierto (1 integración acotada de extracción visual); faltan más E2E | [[.ai-wiki/spec-testing-quality]] |
| 2 | Corregir D-02/D-03/D-04 en `QdrantAdapter` (min_score, exists_by_id, sparse query) | [[.ai-wiki/spec-technical-debt]] |
| 3 | Implementar o retirar el selector de políticas de ingesta (D-05/D-06) | [[.ai-wiki/spec-legacy-baseline]] |
| 4 | Extraer `SearchManualsUseCase` / `SynthesizeResponseUseCase` y `IChunker` (D-12) | [[.ai-wiki/spec-architecture-target]] |
| 5 | Centralizar `os.getenv` y reforzar regla de dependencias (D-07/D-08/D-11) | [[.ai-wiki/spec-contracts-schemas]] |
| 6 | `.env.example`, CI con las cuatro compuertas y fixture mínimo (D-13/D-16/D-17) | [[.ai-wiki/spec-local-environment]] |
| 7 | Definir alcance de audio (D-09) y dependencias explícitas `fastembed`/`onnxruntime` (D-14/D-15) | [[.ai-wiki/spec-multimodal-flows]] |

---

## 7. Protocolo de cierre de cada iteración

1. Spec en `.ai-wiki/` + fila en [[.ai-wiki/00-spec-matrix]] antes de tocar código.
2. TDD Red→Green→Refactor; `mypy --strict` sin errores.
3. Cuatro compuertas `uv run --no-sync ...` en verde (o brecha documentada y aprobada).
4. `maas sync .ai-wiki` y auditoría `maas check`.
5. Actualizar este archivo y `README.md` en la misma iteración.
6. `push` de la rama; el Arquitecto crea/fusiona el PR y retroalimenta.
