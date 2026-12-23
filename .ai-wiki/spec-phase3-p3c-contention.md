# SAD-14 · Fase P3.C: mitigación de colas, cooldown y diagnóstico de picos

Nodo de la orden P3.C. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3a-persistence]] (SAD-12), [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13) y [[.ai-wiki/00-spec-matrix]]. Rama `feat/phase3-p3c-contention-diagnostics` desde `develop` @ `e1bb309` (P3.B mergeado, PR #62).

## 1. Objetivo y diagnóstico

El carril visual diferido ya separa transporte, roles y cola en `LLMCallMetrics`, pero sus decisiones de contención no quedan clasificadas de forma explícita: una pausa aplicada, un presupuesto agotado y una degradación diferida comparten contadores agregados, y las muestras visuales no validan invariantes dimensionales (bytes de imagen, píxeles, payload, contexto, tokens de salida). Además, tras agotar el presupuesto de pausa el flujo sigue invocando al VLM sin espera adaptativa, lo que puede convertir un pico de prefill en una racha de degradaciones.

P3.C formaliza la clasificación de contención, valida dimensiones por muestra, enriquece el desglose temporal del carril diferido, corta los reintentos ciegos cuando el presupuesto se agota y persiste diagnósticos estructurados por tenant.

## 2. Invariantes de dominio

- **Eventos de contención (cerrados):** `pause_applied`, `budget_exhausted`, `deferred_degradation`. Razones cerradas: `latency_trend_elevated`, `abrupt_engine_drop`, `cooldown_budget_exhausted`, `vlm_unavailable`, `vlm_timeout`, `vision_unsupported`, `vlm_error`, `none`.
- **Pausa respetada:** duración > 0, `spent_ms` acumulado no excede el presupuesto y la razón no es de agotamiento.
- **Presupuesto agotado:** duración 0, razón `cooldown_budget_exhausted` y gasto igual o superior al presupuesto restante; no consume modelo.
- **Degradación diferida:** razón de indisponibilidad o error VLM; la unidad permanece reanudable (`pending`), nunca se promueve.
- **Invariantes dimensionales por muestra:** todos los valores no negativos; bytes y píxeles de imagen nulos a la vez o positivos a la vez; el payload que transporta imagen no es menor que sus bytes; los tokens de salida no son negativos.
- **Estado de contención (cerrado):** `nominal`, `elevated` (hubo pausas), `degraded` (hubo degradaciones diferidas), `budget_exhausted` (prioridad máxima). Instantánea cuadrada: `pause_ms <= spent_ms <= budget_ms` y contadores no negativos.
- **Aislamiento:** todo registro y consulta se particiona por tenant validado; sin reutilización cruzada.

## 3. Puertos segregados (ISP)

| Puerto | Operaciones | Consumidor |
|---|---|---|
| `IVisualLatencyRecorder` | `record(tenant_id, event)` | Enriquecimiento diferido |
| `IContentionStateReader` | `snapshot(tenant_id)` | Diagnóstico y cierre de lote |

El enriquecimiento diferido no conoce políticas de transporte: recibe los eventos ya clasificados desde la capa de aplicación.

## 4. Capas y componentes

| Módulo | Responsabilidad | Spec anchor |
|---|---|---|
| `src/domain/services/visual_contention.py` | Taxonomías cerradas, dimensiones con invariantes, evento validado, instantánea y clasificación agregada, acumulador en memoria thread-safe por tenant | [[.ai-wiki/spec-contracts-schemas]] · [[.ai-wiki/spec-multimodal-flows]] |
| `src/domain/ports/visual_contention_metrics.py` | Interfaces segregadas de registro de latencia/dimensiones y consulta de contención | [[.ai-wiki/spec-contracts-schemas]] |
| `src/application/use_cases/enrich_pending_visual.py` | Registra pausas, agotamiento y degradaciones con dimensiones; acumula cola/rol/transporte/inferencia/pausa/persistencia; corta el lote al agotar presupuesto; resumen con formato uniforme | [[.ai-wiki/spec-multimodal-flows]] · [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] |
| `src/application/dtos/ingestion_dtos.py` | Extiende el resultado diferido con desglose y estado de contención, con defaults compatibles | [[.ai-wiki/spec-contracts-schemas]] |
| `src/infrastructure/persistence/contention_diagnostics.py` | Persistencia JSONL por tenant bajo `processed_files_path`, relectura tolerante a cola parcial, índice en memoria y Zero-Log | [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-phase3-p3a-persistence]] |
| `src/infrastructure/composition/root.py` | Cableado del diagnóstico durable al carril diferido | [[.ai-wiki/spec-architecture-target]] |

## 5. Resiliencia y restricciones operativas

- Al agotarse el presupuesto de pausa, el lote deja de invocar al VLM: las unidades restantes permanecen `pending` y el manifiesto registra el sub-lote parcial.
- Un fallo de diagnóstico nunca interrumpe la ingesta ni la promoción; se registra con tipo de error cerrado.
- Se preservan el semáforo 1, la exclusión mutua de modelos pesados y la descarga entre roles.
- No se reintenta en el mismo pase una unidad degradada: queda pendiente para el siguiente.

## 6. Zero-Log y aislamiento

Eventos persistidos solo con taxonomías cerradas, números y dimensiones; sin rutas, hashes crudos, prompts, payloads ni contenido documental. El archivo se ubica bajo el directorio del tenant validado y la instantánea no cruza tenants.

## 7. Estrategia TDD y evidencia

- **Dominio:** invariantes dimensionales, validación de eventos por tipo, clasificación de instantáneas y partición por tenant.
- **Infraestructura:** persistencia durable, relectura tras reinicio, cola parcial ignorada, aislamiento por tenant y ausencia de datos sensibles en logs.
- **Aplicación:** registro de pausa/agotamiento/degradación, corte del lote al agotar presupuesto, desglose temporal y formato uniforme del resumen, con dobles deterministas.
- **Compuertas:** `ruff check`, `ruff format --check`, `mypy`, `pytest` con cobertura >= 80 % y `just gate`; `maas sync`/`check` con ciclos intencionales y verificación de ausencia de bases locales huérfanas.

## 8. No-goals

- Sin cambios al perfil validado de razonamiento, contexto o muestreo del modelo de consulta.
- Sin invocaciones automáticas de visión en el turno estándar de QA.
- Sin cambios al contrato jerárquico de P3.A más allá del consumo de su manifiesto.

## 9. Evidencia de cierre y compuertas

| Compuerta | Resultado |
|---|---|
| `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ `145 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ `Success: no issues found in 71 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ `388 passed, 6 warnings`, cobertura **86.44% >= 80%** |
| `just gate` | ✅ `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ 15 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales) |
| Bases locales residuales | ✅ Ausencia confirmada de `maas-memory.sqlite3*` en el repositorio |

Pruebas P3.C: `tests/unit/domain/test_visual_contention.py` (invariantes dimensionales, validación por tipo de evento, prioridad de estados y partición por tenant), `tests/unit/infrastructure/test_contention_diagnostics.py` (persistencia durable, relectura tras reinicio, aislamiento, cola parcial y Zero-Log) y `tests/unit/application/test_enrich_pending_visual_p3c.py` (muestra dimensional, desglose cola/rol/transporte/inferencia/pausa/persistencia, pausa respetada, corte al agotar presupuesto sin reintentos ciegos, degradación diferida reanudable y aislamiento por tenant). Dobles deterministas, sin Qdrant ni LM Studio reales.

## 10. Hallazgos y decisiones de implementación

- El carril diferido no alimentaba al pacer con las inferencias efectivas ni con los resultados degradados, por lo que el enfriamiento adaptativo nunca reaccionaba en esa ruta. P3.C registra ambos y mantiene el presupuesto acotado.
- Al agotarse el presupuesto, el pase se detiene antes de la siguiente invocación al VLM: la unidad queda pendiente y el sub-lote se registra parcial en el manifiesto. No hay reintento ciego en el mismo pase.
- Las dimensiones se normalizan de forma defensiva antes de validar (bytes/píxeles correlacionados, payload no menor que la imagen), para que una métrica de transporte incompleta no interrumpa el carril.
- El diagnóstico durable vive bajo el directorio del tenant en `processed_files_path`, se relee tras reinicio, descarta solo la cola parcial de una caída y reporta corrupción interior con acción cerrada; nunca registra rutas ni dimensiones en logs.
- Se verificó que la resolución de la memoria transversal de MaaS no dejó bases locales huérfanas en el repositorio; todas las consultas se hacen contra la base compartida explícita.
