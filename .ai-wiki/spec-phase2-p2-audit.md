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
