# SAD-11 · Informe único de auditoría y trazabilidad — Fase 2 (P2): Resiliencia real, gobernanza de identidad y continuidad por ventanas

Nodo de cierre único de la orden Fase 2 (P2). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]] §10.12, [[.ai-wiki/spec-multimodal-flows]] §8.11, [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-testing-quality]] §9, [[.ai-wiki/00-spec-matrix]]. Estado: **Cerrada** (`feat/phase2-p2-resilience-identity-windows`, rama creada desde `develop`, base P1 mergeado `d04e2ad` / PR #58).

## 1. Objetivo y diagnóstico de la línea base P1

P1 cerró la cuadratura contable y añadió enfriamiento adaptativo por tendencia de latencia, pero la recalibración heredada resultó incompatible con las latencias reales observadas en la estación local (32 GB/WSL, 1 worker VLM, exclusión mutua de modelos pesados): inferencias efectivas de 33–43 s y caídas abruptas al techo `llm_vision_read_timeout_seconds=45 s`.

- **Umbrales descalibrados:** `ratio=1.5` con `min_increase_ms=250` ignora una rampa 33→43 s (incremento absoluto de 10 s, ratio máximo ~1.19 < 1.5), y `base_ms=500`/`max_ms=2000`/`budget_ms=10000` no permiten pausas del orden de la latencia del motor. El pacer no reaccionaba ante una caída abrupta al techo, por lo que dos timeouts consecutivos detonaban el aborto global `scope=batch` en cualquier posición de la secuencia.
- **Cierre monolítico:** con `window_size` amplio, el upsert se difería hasta el final del lote; un fallo en el tramo final descartaba documentos completos ya enriquecidos correctamente.
- **Identidad y unicidad:** la admisión de activos equivalentes ocurría tarde (después de abrir turnos de inferencia) y no existía una bitácora auditable de envío único ni de anulación explícita de política.
- **Higiene:** los derivados generados bajo `extracted_images_dir` por ventanas abortadas quedaban en disco, con riesgo de colisión en reintentos posteriores.

P2 corrige la contención a escala real, gobierna la identidad canónica antes de inferir, consolida por ventanas atómicas y limpia únicamente derivados huérfanos, preservando los invariantes de capas, ISP y Zero-Log.

## 2. Solución y anclas de código (SAD, ISP y capas)

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/visual_enrichment_pacer.py` | Recalibración a decenas de segundos: `DEFAULT_RATIO=1.10`, `DEFAULT_MIN_INCREASE_MS=3000`, `DEFAULT_BASE_COOLDOWN_MS=8000`, `DEFAULT_MAX_COOLDOWN_MS=20000`, `DEFAULT_BUDGET_MS=60000`, `MIN_BASELINE_SAMPLES=3`. `baseline_status(tenant_id) -> insufficient\|ready` distingue falta de muestra base; `record_degraded_outcome(tenant_id, reason_code, latency_ms)` ante `abrupt_engine_drop` (taxonomía cerrada de `UNAVAILABLE_REASONS`) programa `min(max_ms, base_ms)` **sin contaminar el promedio móvil**; `record_effective_inference` conserva `latency_trend_elevated` y `CooldownDecision`; `acquire` acota al presupuesto y reporta `cooldown_budget_exhausted`. Sin aborto: el corte global `scope=batch` sigue en `VisualEnrichmentGuard` | [[.ai-wiki/spec-contracts-schemas]] §10.12 · [[.ai-wiki/spec-multimodal-flows]] §8.11 |
| `src/domain/services/visual_enrichment_identity.py` | `VisualEnrichmentAdmission` puro, thread-safe y particionado por tenant: `run_id` opaco (UUID hex de 12 chars), `start_window(window_id)`, `admit(tenant_id, cache_key, force_reingest=False)` con acciones cerradas `admit` / `duplicate` / `policy_override` y alcance de envío único por `(tenant_id, cache_key)` dentro de la ventana; rechazo de clave con tenant ajeno. `VisualEnrichmentCheckpoint` inmutable (`degraded_persisted=0`, `accounting=square`). `plan_artifact_cleanup(chunks, images_root, exclude=())` planifica solo derivados (`vision_*`, `thumb_*`) estrictamente bajo `images_root`, excluye symlinks, originales y artefactos protegidos de ventanas confirmadas | [[.ai-wiki/spec-contracts-schemas]] §10.12 · [[.ai-wiki/spec-multimodal-flows]] §8.11 |
| `src/domain/services/visual_enrichment_telemetry.py` | Extensión de contadores cerrados: `dispatch_unique`, `dedup_collapsed`, `policy_overrides`, `windows_committed`, `windows_quarantined`, `checkpoints`, `artifacts_cleaned`, `artifact_cleanup_failures`, `run_id` opaco y `baseline=insufficient\|ready`. Cuadratura P1 intacta (`accounting=square\|mismatch`, `unaccounted`, `aborted_pending`) | [[.ai-wiki/spec-contracts-schemas]] §10.10/§10.12 · [[.ai-wiki/spec-multimodal-flows]] §8.9/§8.11 |
| `src/application/use_cases/ingest_manual.py` | Admisión y colapso de duplicados **antes** de abrir turnos de inferencia con mapa de representaciones compartido por ventana; `record_dispatch_unique` solo en envío VLM efectivo; degradados nunca entran en caché ni en el mapa de reutilización de la ventana; `_commit_window` persiste micro-lotes y publica `VISUAL_ENRICHMENT_CHECKPOINT`; ventana con degradado entra en cuarentena sin consolidarse; aborto `scope=batch` conserva checkpoints previos, descarta ventana activa y posteriores y limpia derivados huérfanos protegiendo ventanas confirmadas; `VISUAL_ENRICHMENT_DIAG` opt-in y `baseline` informado al cierre | [[.ai-wiki/spec-multimodal-flows]] §8.5/§8.6/§8.9/§8.10/§8.11 · [[.ai-wiki/spec-contracts-schemas]] §10.7/§10.10/§10.11/§10.12 |
| `src/infrastructure/config/settings.py` | Recalibración `ratio=1.10`, `min_increase_ms=3000`, `base_ms=8000`, `max_ms=20000`, `budget_ms=60000` (`max_ms/1000=20 s <= llm_queue_timeout_seconds=60 s`, `queue_timeout >= vision_read_timeout=45 s`); `ingest_vlm_force_reingest=False` (anulación explícita auditada), `ingest_diagnostics_enabled=False` (opt-in de desarrollo/pruebas), `ingest_artifact_cleanup_enabled=True`; validador `budget_ms >= max_ms` | [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-contracts-schemas]] §10.12 |

**Fronteras e invariantes preservados:** sin cambios en `ILLMEngine`, `IVisualEnrichmentCache` ni `CompositionRoot`; precedencia canónica de activo analítico (`vision_path` → `vision_paths` → `image_path` → `image_paths`, miniaturas excluidas), sin degradación por defecto a miniaturas; 1 worker efectivo con VLM, exclusión mutua de modelos pesados, preflight pasivo de roles, reutilización y colapso de duplicados neutrales en rachas y promedio móvil, no reutilización ni persistencia de degradados, sin consolidación de resultados parciales, propagación de `LLMInferenceError`, particionamiento estricto por `tenant_id` y Zero-Log en salida normal (sin rutas, hashes crudos, prompts, endpoints ni IDs de modelo).

## 3. Evaluación comparativa controlada (P1 `d04e2ad` vs P2)

Corpus real `data/smoke_test` (2 PDFs, 261 chunks, 119 piezas visuales elegibles) con `PyMuPDFAdapter`, repositorio y embeddings en memoria (sin Qdrant/LM Studio). Para reproducir la escala observada sin cargar modelos pesados ni saturar la estación se inyectó un **reloj virtual determinista** en `time.perf_counter`/`time.sleep` y en `sleeper` del pacer: cada inferencia consume 33–45 s virtuales y cada espera de enfriamiento avanza el reloj virtual en su duración exacta. Las cifras `*_ms` y `virtual_s` son, por tanto, **tiempo simulado a escala real**, no reloj de pared. Configuración P1: `window=5, ratio=1.5, min_increase_ms=250, base_ms=500, max_ms=2000, budget_ms=10000`. Configuración P2: defaults P2 (`ratio=1.10, min_increase_ms=3000, base_ms=8000, max_ms=20000, budget_ms=60000`).

### 3.1 Presión 33–45 s con recuperación tras pausa >= 7 s (`ramp_33_45`, `ramp_recoverable`)

| Escenario / línea base | `action` | `reused` | `inferred` | `degraded` | `vlm_calls` | `cooldown_events` (`reasons`) | `cooldown_ms` | `accounting` | `windows_quarantined` | `artifacts_cleaned` | `virtual_s` |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|
| `ramp_33_45` P1 | `aborted` | 5 | 4 | 2 | 6 | 0 (`none`) | 0.0 | `square` (`aborted_pending=1`) | n/a | n/a | 241.0 |
| `ramp_33_45` P2 | **`completed`** | **61** | **55** | 3 | 58 | **7** (`abrupt_engine_drop:2, latency_trend_elevated:5`) | **60000.0** | `square` | 1 | 238 | 2193.0 |
| `ramp_recoverable` P1 | `aborted` | 5 | 4 | 2 | 6 | 0 (`none`) | 0.0 | `square` (`aborted_pending=1`) | n/a | n/a | 241.0 |
| `ramp_recoverable` P2 | **`completed`** | **61** | **56** | 2 | 58 | **3** (`abrupt_engine_drop:1, latency_trend_elevated:2`) | **28608.7** | `square` | 1 | 238 | 2026.6 |

P1 nunca disparó enfriamiento (rampas 33→43 s por debajo de `ratio=1.5` y sin reacción ante caída abrupta) y abortó tras 2 degradados consecutivos con 0 chunks persistidos. P2 distinguió tendencia elevada de caída abrupta (`baseline=ready`), aplicó pausas acotadas dentro del presupuesto de 60 s, recuperó el motor tras el techo de 45 s y completó 261 chunks con 55–56 inferencias efectivas y 61 reutilizaciones (ahorro latencial estimado `reuse_saved_ms=2279664.0` / `2108904.5`). En ambos casos la ventana única con degradados **no se consolidó** (`windows_committed=0`, `windows_quarantined=1`) y se limpiaron los 238 derivados huérfanos. `dispatch_unique == vlm_calls == 58` en P2 (unicidad de envío verificada).

### 3.2 Continuidad por ventanas y checkpoints (`checkpoint_continuity`, `window_size=1`)

| Línea base | `action` | `inferred` | `degraded` | `cooldown_reasons` | `checkpoints` | `persisted_chunks` | `upsert_batches` | `accounting` |
|---|---|---:|---:|---|---:|---:|---:|---|
| P1 | `aborted` | 40 | 2 | `none` | 0 | **0** | 0 | `square` |
| P2 | `aborted` | 40 | 2 | `abrupt_engine_drop:1` (8000.0 ms) | **1** | **95** | 1 | `square` |

Primer PDF (95 chunks) completamente persistido en la ventana 0 antes de que el segundo PDF agotara la racha de disponibilidad; el checkpoint es inmutable con `degraded_persisted=0` y `accounting=square`. P1, al diferir el upsert hasta el final, perdió el documento completo. Se limpiaron los 96 derivados de la ventana activa no consolidada sin tocar los de la ventana confirmada.

### 3.3 Unicidad de envío y colapso temprano (`dedup_collapse`, 6 activos canónicos idénticos, caché desactivada)

| Línea base | `vlm_calls` | `inferred` | `reused` | `dispatch_unique` | `dedup_collapsed` | `accounting` | `persisted_chunks` |
|---|---:|---:|---:|---:|---:|---|---:|
| P1 | **6** | 6 | 0 | n/a | n/a | `square` | 6 |
| P2 | **1** | 1 | 5 | **1** | **5** | `square` | 6 |

P2 colapsa las 5 repeticiones antes de abrir turnos de inferencia y respalda la representación única en la ventana (`reuse_saved_ms=165000.0` a escala 33 s). `run_id` opaco y `VISUAL_ENRICHMENT_DIAG` opt-in permiten auditar `dispatch_unique` por ventana sin exponer rutas ni hashes.

### 3.4 Higiene de derivados tras aborto (`artifact_cleanup`)

| Línea base | `action` | `cooldown_reasons` | `artifacts_cleaned` | `orphan_still_on_disk` | `accounting` |
|---|---|---|---:|---|---|
| P1 | `aborted` | `none` | n/a | **`True`** | `square` |
| P2 | `aborted` | `abrupt_engine_drop:1` (8000.0 ms) | **1** | **`False`** | `square` |

`plan_artifact_cleanup` restringe la eliminación a derivados bajo `extracted_images_dir`, excluye symlinks, originales y artefactos protegidos de ventanas confirmadas (verificado en pruebas unitarias y de orquestación).

### 3.5 Semántica de reingesta forzada y cuarentena

`ingest_vlm_force_reingest=True` produce `policy_override` auditable, invalida reutilización de caché y nunca persiste degradados: en la prueba de orquestación, la segunda corrida con anulación de política y fallo sostenido aborta `scope=batch` con `policy_overrides=2`, `windows_committed=0`, `windows_quarantined=0` y `accounting=square`. La reutilización y el colapso de duplicados no alteran la racha global ni el promedio móvil.

## 4. Compuertas, pruebas y grafo

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `uv run --no-sync ruff check .` | ✅ | `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ | `119 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ | `Success: no issues found in 59 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ | `292 passed, 6 warnings`, cobertura **85.17% >= 80%** |
| `just gate` | ✅ | `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ | 12 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales por wikilinks bidireccionales) |

Cobertura añadida en P2: `VisualEnrichmentAdmission` (unicidad por ventana/tenant, `policy_override`, checkpoints inmutables, `plan_artifact_cleanup` con `exclude` y protección de raíz/symlinks), recalibración del pacer (`baseline=insufficient|ready`, `abrupt_engine_drop` sin contaminar promedio, tendencia 33→43 s, tolerancia a jitter < 3 s), telemetría P2 y orquestación de `IngestManualUseCase` (colapso de duplicados antes de inferir, `VISUAL_ENRICHMENT_DIAG` sin rutas, aborto `scope=batch` con checkpoints previos, limpieza protegida y `baseline` al cierre). Suite completa sin Qdrant/LM Studio reales.

## 5. Adenda P2.1 (hotfix quirúrgico) · Observabilidad de concurrencia/transporte y coherencia de presupuestos

Estado: **Cerrada**. Rama `fix/p2-1-observability-transport-config` desde `develop` @ `bcd03c1` (P2 mergeado, PR #59). Alcance estrictamente P2.1: no reabre P2 ni rediseña ventanas, persistencia durable ni el desacoplamiento base de P3.A/P3.B. Evidencia empírica de referencia (30 págs., `.env` vigente): `chunks=95`, `eligible=71`, `reused=31`, `inferred=40`, `degraded=0`, `windows_committed=1`, `checkpoints=1`, `accounting=square`, `total_s=1769.535`, picos VLM `108262.6 ms` (media ~43.8 s), `cooldown_events=5`, `cooldown_budget_exhausted=11`.

### 5.1 Hallazgos de auditoría (divergencias frente a lo asumido en la orden)

1. **Concurrencia mal atribuida:** `IngestManualUseCase._effective_max_workers()` devuelve `1` cuando hay motor VLM y `ingest_vlm_enrichment_enabled`, pero `INGEST_CONFIG` registraba `max_workers=1 (source=settings.ingest_max_workers)` aun con `INGEST_MAX_WORKERS=2` en `.env`. El origen real es el guardrail de serialización VLM; el valor configurado no aparecía. El cálculo se repetía por ventana sin trazabilidad.
2. **Puntos de espera sin desglose:** `LocalLLMAdapter._acquire_slot()` ya medía la espera en cola y la publicaba en `LLMCallMetrics.queue_wait_seconds`, pero la ingesta la descartaba. La activación/cambio de rol (exclusión mutua + hook de liberación) y la petición HTTP/transporte VLM quedaban diluidas en `total_seconds`. `_commit_window` no medía la consolidación del checkpoint (embed + upsert + emisión).
3. **Presupuestos incoherentes con el bloque vigente:** `Settings` mantiene defaults `llm_vision_read_timeout_seconds=45.0`, `llm_queue_timeout_seconds=60.0` y `llm_timeout_seconds=180`, mientras la operación validada usa `120.0 s` (visión), `120.0 s` (cola) y `300 s` (texto/generación). Además, `llm_generation_read_timeout_seconds` existe pero el adaptador no lo cablea: la lectura de generación usa `llm_timeout_seconds`, confundiendo el presupuesto dedicado con el legado global.
4. **Semántica de `windows_committed` / `checkpoints`:** ambos contadores incrementan solo por ventana limpia consolidada (1 checkpoint por ventana). Ante aborto, la ventana activa y las posteriores no se persisten; los checkpoints previos permanecen y los derivados no confirmados se limpian. Una ventana degradada entra en cuarentena sin consolidarse. Si un micro-lote de `_commit_window` falla, el checkpoint se emite con `chunks_persisted < window_chunks` (persistencia parcial silenciosa) — se hace visible con `requested=` y queda como pendiente de P3, sin cambiar la semántica en P2.1.
5. **`cooldown_budget_exhausted`:** se contabiliza por evento con duración 0 y sin entrar en `cooldown_reasons`; agotado el presupuesto (`budget_ms=60000`) no hay espera adaptativa y la única contención restante es la serialización VLM (semáforo 1 + exclusión mutua). Es un límite de escalamiento para P3, no un defecto de P2.1.

### 5.2 Cambios P2.1

| Módulo | Cambio | Spec anchor |
|---|---|---|
| `src/application/use_cases/ingest_manual.py` | `_worker_plan() -> (configured, effective, source)`; `_effective_max_workers()` delega. `INGEST_CONFIG` publica `max_workers` (cap por archivos), `configured`, `effective`, `source=vlm_serial_guard\|settings.ingest_max_workers` y `vlm_enabled`. `_enrich_visual_chunks` consume `LLMCallMetrics` (solo si el motor lo soporta) y registra desglose; `VISUAL_ENRICHMENT source=vlm` añade `vlm_ms`, `queue_ms`, `role_ms`, `transport_ms`, `residual_ms`. `_commit_window` mide consolidación y emite `persist_ms`/`requested`; devuelve también los segundos de checkpoint. `INGEST_METRICS` añade `checkpoint_s` y `telemetry_s` | [[.ai-wiki/spec-multimodal-flows]] §8.5/§8.9 · [[.ai-wiki/spec-contracts-schemas]] §10.10 |
| `src/domain/models/telemetry.py` | `LLMCallMetrics` añade `role_activation_seconds` y `transport_seconds` (defaults `0.0`, compatibles); documentan la partición de `total_seconds` junto a `queue_wait_seconds` | [[.ai-wiki/spec-contracts-schemas]] §10.7 |
| `src/infrastructure/adapters/local_llm_adapter.py` | `analyze_image` mide espera en cola (también al agotarse), entrada al contexto de activación de rol y transporte HTTP; los publica en `LLMCallMetrics`. `generate_response` conserva su semántica y usa el presupuesto de generación resuelto | [[.ai-wiki/spec-contracts-schemas]] §10.5/§10.7 |
| `src/infrastructure/adapters/model_lifecycle.py` | El log `MODEL_LIFECYCLE action=role_switch` añade `lock_wait_ms` y `release_ms` (números, Zero-Log) | [[.ai-wiki/spec-architecture-target]] §2.7 |
| `src/domain/services/visual_enrichment_telemetry.py` | Acumuladores `queue_ms`, `role_ms`, `transport_ms`, `checkpoint_ms` y métodos `record_vlm_breakdown` / `record_checkpoint_consolidation`; la cuadratura (`accounting`, `unaccounted`, `aborted_pending`) no cambia | [[.ai-wiki/spec-contracts-schemas]] §10.10 |
| `src/infrastructure/config/settings.py` | Defaults alineados al bloque vigente: visión `120.0`, cola `120.0`, legado texto `300`. Propiedad `effective_generation_read_timeout_seconds`: si `llm_generation_read_timeout_seconds` fue configurado explícitamente gana; si no, se usa `llm_timeout_seconds` (compatibilidad, preserva el `300` de `.env`). Validador existente `queue >= vision` se mantiene | [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-contracts-schemas]] §10.8 |

**Zero-Log (taxonomía cerrada):** las únicas claves nuevas son numéricas o booleanas (`max_workers`, `configured`, `effective`, `source`, `vlm_enabled`, `vlm_ms`, `queue_ms`, `role_ms`, `transport_ms`, `residual_ms`, `persist_ms`, `checkpoint_ms`, `requested`, `checkpoint_s`, `telemetry_s`, `lock_wait_ms`, `release_ms`). No se registran rutas, prompts, hashes crudos, payloads ni contenido documental.

### 5.3 Pendientes para P3 (fuera de alcance P2.1)

- Persistencia parcial de una ventana cuando falla un micro-lote de upsert (hoy el checkpoint refleja lo persistido).
- Agotamiento del presupuesto de enfriamiento: evaluar presupuesto por inferencia o rearme acotado en lugar de dejar de enfriar hasta el final del lote.

### 5.4 Compuertas y evidencia de cierre

Estado: **Cerrada**. Rama `fix/p2-1-observability-transport-config` (commit P2.1 desde `develop` @ `bcd03c1`).

| Compuerta | Resultado | Evidencia |
|---|---|---|
| `uv run --no-sync ruff check .` | ✅ | `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ | `120 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ | `Success: no issues found in 59 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ | `308 passed, 6 warnings`, cobertura **85.44% >= 80%** |
| `just gate` | ✅ | `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ | 12 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales) |

Pruebas P2.1: nueva suite `tests/unit/application/test_ingest_manual_p2_1.py` (plan de workers y origen del log, desglose cola/rol/transporte, consolidación de checkpoint) más extensiones en `test_visual_enrichment_telemetry.py`, `test_local_llm_adapter.py`, `test_model_lifecycle.py` y `test_settings.py`.

Evidencia de configuración (`.env` vigente, sin revertir valores): `INGEST_MAX_WORKERS=2`, `INGEST_VLM_ENRICHMENT_ENABLED=True`, `LLM_VISION_READ_TIMEOUT_SECONDS=120.0`, `LLM_QUEUE_TIMEOUT_SECONDS=120.0`, `LLM_TIMEOUT_SECONDS=300`, `effective_generation_read_timeout_seconds=300.0`.

Muestras reales de log (corrida de pruebas):

```text
INGEST_CONFIG | max_workers=1 | configured=2 | effective=1 | source=vlm_serial_guard | vlm_enabled=true
VISUAL_ENRICHMENT | kind=table | source=vlm | action=enriched | reason=none | elapsed_ms=0.3 | vlm_ms=1000.0 | queue_ms=200.0 | role_ms=300.0 | transport_ms=400.0 | residual_ms=100.0
VISUAL_ENRICHMENT_SUMMARY | ... inference_ms=0.3 | queue_ms=400.0 | role_ms=600.0 | transport_ms=800.0 | checkpoint_ms=0.5 | ... accounting=square | unaccounted=0 | ... windows_committed=1 | checkpoints=1 ...
INGEST_METRICS | ... checkpoint_s=0.010 | telemetry_s=0.000 | ...
```
