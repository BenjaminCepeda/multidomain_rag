# SAD-10 · Informe único de auditoría y trazabilidad — Fase 2 (P1): Contención adaptativa y trazabilidad de ingesta

Nodo de cierre único de la orden Fase 2 (P1). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]] §10.11, [[.ai-wiki/spec-multimodal-flows]] §8.10, [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-testing-quality]] §8, [[.ai-wiki/00-spec-matrix]]. Estado: **Cerrada** (`feat/adaptive-visual-enrichment-p1`, rama creada desde `develop`, base P0 mergeado `ad1e23f` / PR #57).

## 1. Objetivo y diagnóstico

P0 resolvió la indisponibilidad sostenida con corte global `scope=batch`, reutilización neutral y telemetría cerrada, pero no distinguía incrementos transitorios de latencia de una caída del servicio: ante una subida de latencia encadenaba ventanas de espera VLM y fallos ciegos sin enfriamiento adaptativo, sin cuadratura contable del resumen y sin revisión explícita de ventanas acotadas/reanudables (SAD-02 §5.3/§5.7).

Fase 2 (P1) añade contención adaptativa **antes** de encadenar fallos, audita la cuadratura del total elegible y procesa los archivos en ventanas acotadas con persistencia diferida, sin sustituir el corte global por indisponibilidad sostenida.

## 2. Solución y anclas de código (SAD, ISP y capas)

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/visual_enrichment_pacer.py` | `VisualEnrichmentPacer` puro y particionado por `tenant_id`: promedio móvil de **inferencias efectivas** (`deque` acotada, `Lock`), excluyendo reutilizaciones de caché y degradados; decisión `CooldownDecision` por incremento sobre el promedio anterior (`>= min_increase_ms`, `latency >= ratio * baseline`, `>= 3` muestras), duración `min(max_ms, base_ms * min(2.0, ratio))`; `start_batch` reinicia presupuesto agregado por lote conservando el promedio; `acquire` consume la decisión, acota al presupuesto restante y duerme de forma controlada (`sleeper` inyectable); taxonomía cerrada `latency_trend_elevated` / `cooldown_budget_exhausted` | [[.ai-wiki/spec-contracts-schemas]] §10.11 · [[.ai-wiki/spec-multimodal-flows]] §8.10 |
| `src/domain/services/visual_enrichment_telemetry.py` | Extensión de contadores cerrados: `eligible_omitted`, `aborted_pending`, `cooldown_events`, `cooldown_ms`, `cooldown_reasons`, `cooldown_budget_exhausted`, `windows`, `window_size`, `accounting=square\|mismatch`, `unaccounted`; `record_eligible_skip` elimina el doble conteo de elegibles omitidos | [[.ai-wiki/spec-contracts-schemas]] §10.11 · [[.ai-wiki/spec-multimodal-flows]] §8.10 |
| `src/application/use_cases/ingest_manual.py` | Orden de compuertas: `plan` → guarda (`check_before_inference`, fail-fast antes de cualquier espera) → caché (reutilización neutral) → enfriamiento (solo en miss) → inferencia → guarda (`record_outcome`) → pacer (`record_effective_inference` solo si no degradado) → telemetría. Ventanas de `ingestion_batch_size_extended` archivos por lote, con upsert diferido hasta concluir **todas** las ventanas sin aborto; reanudación vía caché determinista y dedup por hash | [[.ai-wiki/spec-multimodal-flows]] §8.5/§8.6/§8.9/§8.10 · [[.ai-wiki/spec-contracts-schemas]] §10.7/§10.10/§10.11 |
| `src/infrastructure/config/settings.py` | Siete campos `ingest_adaptive_cooldown_*` y validador de presupuestos: `base <= max`, `max_ms/1000 <= llm_queue_timeout_seconds`, `queue_timeout >= vision_read_timeout`; ventanas alineadas con `ingestion_batch_size_extended` (default 10) | [[.ai-wiki/spec-local-environment]] §3 · [[.ai-wiki/spec-contracts-schemas]] §10.11 |

**Cuadratura contable:** todo chunk `chunks` es `eligible` o `omitted` no elegible; todo chunk `eligible` se resuelve en exactamente uno de `reused`, `inferred`, `degraded`, `eligible_omitted` o `aborted_pending = max(0, eligible - (reused + inferred + degraded + eligible_omitted))` (solo en `action=aborted`). `accounting=square` exige `eligible == reused + inferred + degraded + eligible_omitted + aborted_pending` y `chunks == eligible + omitted - eligible_omitted`; cualquier desviación publica `accounting=mismatch` con `unaccounted > 0`.

**Fronteras e invariantes preservados:** sin cambios en `ILLMEngine`, `IVisualEnrichmentCache` ni `CompositionRoot`; 1 worker con VLM, exclusión mutua de modelos pesados, preflight de roles, reutilización neutral en rachas y promedio móvil, no reutilización ni persistencia de estados degradados, sin índice parcialmente enriquecido, propagación de errores críticos y Zero-Log.

## 3. Evaluación comparativa controlada (P0 `ad1e23f` vs P1)

Corpus `data/smoke_test`: 2 PDFs, 261 chunks, 119 elegibles. Stub VLM determinista: 0.02 s inferencia efectiva, 0.08 s timeout de indisponibilidad; escenario `ramp` simula presión creciente de latencia con recuperación tras espera <= 0.35 s. Configuración P1 de evaluación: `window=5`, `ratio=1.4`, `min_increase_ms=100`, `base_ms=600`, `max_ms=1200`, `budget_ms=12000` (dentro de `llm_queue_timeout_seconds=60 s`). Los upserts se registran con repositorio en memoria sin tocar Qdrant.

### 3.1 Presión de latencia transitoria (`ramp`): enfriamiento antes de fallos ciegos

| Línea base | `action` | `reused` | `inferred` | `degraded` | `vlm_calls` | `cooldown_events` | `cooldown_ms` | `accounting` | `upserts` / `chunks` | `elapsed_s` |
|---|---|---:|---:|---:|---:|---:|---:|---|---|---:|
| P0 (`ad1e23f`) | `aborted` | 6 | 6 | **2** | 8 | n/a | n/a | sin campo | **0 / 0** | 8.23 |
| P1 | **`completed`** | 61 | **57** | **1** | 58 | **5** (`latency_trend_elevated:5`) | **5731.1** | `square` (`unaccounted=0`, `aborted_pending=0`) | **2 / 261** | 13.86 |

P1 detectó la tendencia ascendente sobre el promedio móvil de inferencias efectivas, aplicó 5 esperas acotadas (máx. 1.2 s cada una, 5.73 s agregados dentro del presupuesto de 12 s), evitó encadenar dos timeouts consecutivos y completó el lote con 118/119 elegibles enriquecidos. P0 abortó tras 2 degradaciones sin persistir nada. La latencia adicional (~5.6 s) es el coste explícito y presupuestado de la contención.

### 3.2 Régimen sano, frío y caliente (`healthy`)

| Corrida / línea base | `reused` | `inferred` | `enriched` | `degraded` | `inference_ms` | `reuse_saved_ms` | `cooldown_events` | `accounting` | `elapsed_s` |
|---|---:|---:|---:|---:|---:|---:|---:|---|---:|
| P0 fría | 61 | 57 | 118 | 1 | 1169.8 | 1251.8 | n/a | sin campo | 6.45 |
| P1 fría | 61 | 57 | 118 | 1 | 1172.9 | 1255.2 | **0** | `square` | 7.94 |
| P0 caliente | 118 | 0 | 118 | 1 | 0.0 | 2421.6 | n/a | sin campo | 5.88 |
| P1 caliente | 118 | 0 | 118 | 1 | 0.0 | 2428.0 | **0** | `square` | 6.77 |

Sin tendencia elevada el pacer permanece inactivo (0 esperas); se preservan la distinción `reused` vs `inferred` y la estimación de ahorro por repetición. El único degradado (artefacto ausente) se reintenta en la segunda corrida y nunca se cachea.

### 3.3 Ventanas acotadas y reanudación sin re-enriquecimiento (`resume`, `window_size=1`)

| Corrida / línea base | `windows` | `window_size` | `reused` | `inferred` | `vlm_calls` | `accounting` | `upserts` / `chunks` | `elapsed_s` |
|---|---:|---:|---:|---:|---:|---|---|---|
| P0 corrida 1 | n/a | n/a | 61 | 57 | 58 | sin campo | 2 / 261 | 7.28 |
| P1 corrida 1 | **2** | **1** | 61 | 57 | 58 | `square` | 2 / 261 | 6.74 |
| P0 corrida 2 | n/a | n/a | 118 | 0 | 1 | sin campo | 2 / 261 | 6.31 |
| P1 corrida 2 | **2** | **1** | 118 | **0** | 1 | `square` | 2 / 261 | 6.26 |

Persistencia diferida al cierre de todas las ventanas y reanudación por caché determinista + dedup por hash sin re-enriquecer los 118 activos ya resueltos.

### 3.4 Indisponibilidad sostenida (`degraded`, caché parcial 80%): corte global intacto

| Línea base | `action` | `reused` | `degraded` | `vlm_calls` | `cooldown_events` | `accounting` | `aborted_pending` | `upserts` / `chunks` | `elapsed_s` |
|---|---|---:|---:|---:|---:|---|---:|---|---:|
| P0 (`ad1e23f`) | `aborted` (`scope=batch`) | 5 | 2 | 2 | n/a | sin campo | n/a | 0 / 0 | 5.69 |
| P1 | `aborted` (`scope=batch`) | 5 | 2 | 2 | **0** | `square` (`unaccounted=0`) | **1** | 0 / 0 | 6.59 |

El enfriamiento **no reemplaza** el aborto global: la guarda falla antes de abrir ventanas de espera (`check_before_inference`), por lo que no se pierde presupuesto de enfriamiento (`cooldown_events=0`), no se indexa corpus parcial y la cuadratura del aborto hace explícito el elegible pendiente en `aborted_pending=1`. Durante el desarrollo de P1 se detectó y corrigió una discrepancia real en esta ruta (`accounting=mismatch | unaccounted=1`) mediante `aborted_pending`.

## 4. TDD, compuertas y auditoría de seguridad

- **RED → GREEN → REFACTOR:** nuevos `tests/unit/domain/test_visual_enrichment_pacer.py` (promedio móvil, decisión acotada, presupuesto por lote, reanudación, aislamiento por tenant, inactivo si estable o deshabilitado), `tests/unit/application/test_ingest_manual_p1.py` (enfriamiento con telemetría de motivo/duración, neutralidad de caché, `record_eligible_skip` sin doble conteo, aborto global prevalente, ventanas y reanudación) y extensiones en `tests/unit/domain/test_visual_enrichment_telemetry.py` (cuadratura `square|mismatch`, `aborted_pending`, taxonomía de motivos).
- **Compuertas:** `ruff check .` ✅ · `ruff format --check .` ✅ (115 archivos) · `mypy` ✅ (58 fuentes) · `pytest -q` ✅ **277/277**, cobertura **84.56% >= 80%** · `just gate` ✅.
- **Zero-leak y aislamiento:** todos los campos de `VISUAL_ENRICHMENT`, `VISUAL_ENRICHMENT | action=cooldown` y `VISUAL_ENRICHMENT_SUMMARY` pertenecen a taxonomías cerradas; sin rutas, hashes crudos, prompts, endpoints, IDs de modelo ni contenido. Promedios móviles, rachas, presupuestos de enfriamiento, caché y telemetría particionados estrictamente por `tenant_id`.
- **Grafo `maas`:** `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag sync .ai-wiki` + `check`; 11 nodos, 0 enlaces colgantes, 0 nodos aislados (ciclos por wikilinks bidireccionales, por diseño).

## 5. Trazabilidad

Especificación → código → prueba → evidencia: §10.11/§8.10 → `visual_enrichment_pacer.py`, `visual_enrichment_telemetry.py`, `ingest_manual.py`, `settings.py` → `test_visual_enrichment_pacer.py`, `test_visual_enrichment_telemetry.py`, `test_ingest_manual_p1.py` → sección 3 de este nodo. Registro transaccional en `MEMORY.md` y guía humana en `README.md`.
