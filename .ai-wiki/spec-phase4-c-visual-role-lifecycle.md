# SAD-18 · Entregas A.3 y B.3: ciclo de vida y exclusión mutua del rol visual

Nodo de la orden de estabilización (especificación en Entrega A, implementación TDD en Entrega B, rama `feat/phase4-stabilization-impl` desde `develop` @ `61b8c50`). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase3-p3c-contention]] (SAD-14), [[.ai-wiki/spec-phase4-b-qa-routing-resilience]] (SAD-17) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 **Revertida**).

## 1. Objetivo y diagnóstico sobre la línea base vigente

La línea base dispone de un sondeo pasivo de disponibilidad por rol (`check_role_availability` → `LLMServiceStatus` con `ServiceRole` y `RoleAvailabilityReason`) y de un gestor de ciclo de vida que serializa roles y libera recursos de forma *best-effort* en el cambio (`llm_model_unload_on_role_switch`, presupuesto `ingest_peak_memory_budget_mb`). Sin embargo:

1. **El sondeo pasivo solo protege la ingesta:** el preflight de ingesta verifica roles, pero el turno de consulta que adjunta imágenes decide el rol (`vision` si hay imágenes adjuntas, `chat` en caso contrario) y entra en la activación síncrona **sin evaluar la residencia efectiva del rol visual ni el presupuesto de memoria**.
2. **Role switch síncrono dentro del presupuesto de lectura:** cuando solo el modelo de chat (`qwen3-14b`) está residente en LM Studio y el turno activa el modelo de visión (`qwen2.5-vl-7b-instruct`), la carga/swap síncrona consume el presupuesto de lectura de visión (`~120 s`) y termina en `LLMInferenceError` en `phase=vision`. La única salida actual es el reintento en modo texto tras rechazo multimodal (`multimodal_rejected`), que no distingue "rol ausente" de "error de transporte".
3. **Riesgo para la exclusión mutua en 32 GB RAM/WSL:** activar un rol sin comprobar residencia ni presupuesto puede provocar descargas/cargas no planificadas y contaminar la concurrencia efectiva 1 del carril visual diferido.

Este nodo corrige la causa raíz de estabilidad aislada tras el reverso de P3.D, **sin aumentar timeouts ni modificar el perfil validado de razonamiento/contexto/muestreo**.

## 2. Invariante de verificación de residencia previa

Antes de comprometer cualquier turno o lote que vaya a adjuntar imágenes o invocar visión, debe evaluarse la **disponibilidad/residencia efectiva del rol visual** y el **presupuesto de memoria** mediante el estado pasado del servicio (sin inferencia de prueba y sin forzar carga/descarga):

- **INV-C1 (residencia previa):** `ServiceRole.VISION.available` debe ser afirmativo con `RoleAvailabilityReason.OK` y el presupuesto de memoria debe compatibilizar el rol antes de iniciar la activación síncrona del turno. La verificación es obligatoria tanto en QA con adjunción como en el carril visual diferido; la ingesta conserva su preflight *fail-fast*.
- **INV-C2 (presupuesto de memoria):** la activación del rol visual respeta `ingest_peak_memory_budget_mb` y la concurrencia efectiva 1; si el presupuesto no puede garantizarse, se aplica degradación trazable en lugar de cargar el modelo.
- **INV-C3 (no destructivo):** la verificación previa no descarga modelos residentes, no invalida cachés ni promueve ni borra artefactos. La descarga *best-effort* entre roles sigue gobernada exclusivamente por `llm_model_unload_on_role_switch` y el gestor de ciclo de vida.

## 3. Comportamiento cuando el rol visual no está listo

Se define una **taxonomía cerrada de degradación no destructiva**, sin reintentos ciegos ni role switch síncrono implicado en el presupuesto de lectura de visión:

| Resultado | Condición | Efecto observable |
|---|---|---|
| `defer` | Rol visual no residente, rol textual disponible y existe evidencia textual o cobertura parcial útil | Se responde sobre texto sin adjuntar imágenes; `degraded_phase=vision`, `degradation_code=vision_role_unavailable`, cobertura parcial propagada, sin invocación VLM |
| `controlled_reject` | Rol visual no residente y no hay base textual suficiente para una respuesta útil | Rechazo controlado con `vision_role_unavailable` y estado de servicio, sin inferencia de prueba ni reintento automático |
| `traceable_degradation` | Presupuesto de memoria insuficiente o cambio de rol requerido dentro de un lote diferido | Degradación explícita del lote/turno (`vision_memory_budget_exceeded` o `vision_switch_deferred`) con aborto o diferimiento reentrante, preservando la integridad del manifiesto (SAD-16) |
| `multimodal_rejected` | El servidor rechaza el payload multimodal pese a la verificación previa | Retorno acotado a texto, ya contemplado en la línea base, registrando la causa sin confundirla con ausencia de rol |

**Prohibiciones:**
- No se permite iniciar un *role switch* síncrono hacia visión como parte de la espera de lectura de una petición de consulta sin haber verificado residencia y presupuesto.
- No se permiten reintentos ciegos de visión tras `vision_role_unavailable`, `vision_role_timeout` o `vision_memory_budget_exceeded`; la reanudación del carril diferido es determinista y reentrante (SAD-13/SAD-14).
- No se altera el modelo de concurrencia (1 worker efectivo cuando VLM está habilitado) ni la exclusión mutua entre roles pesados.

## 4. Contrato de observabilidad y particionamiento

- **Códigos cerrados:** `vision_role_unavailable`, `vision_role_timeout`, `vision_memory_budget_exceeded`, `vision_switch_deferred`, junto con los existentes de transporte (`timeout`, `unavailable`, `circuit_open`, `http_error`, `transport_error`, `protocol_error`).
- **Desglose temporal:** `precheck`, `role_switch`, `queue`, `transport`, `inference`, `fallback`, coherente con las métricas de P2.1/P3.C y con `accounting=square`, sin mezclar el tiempo de verificación pasiva con el de inferencia.
- **Zero-Log:** contadores y códigos agregados por tenant; sin registrar rutas, hashes crudos, *prompts*, *payloads*, dimensiones de imagen vinculadas a contenido ni texto documental.
- **Multi-inquilino:** la disponibilidad y las decisiones de degradación se evalúan y contabilizan por `tenant_id`; un rechazo o degradación de un tenant no bloquea ni contamina a otro.

## 5. Fronteras hexagonales e ISP

- El puerto de estado de rol y el gestor de ciclo de vida permanecen segregados del puerto de inferencia; el caso de uso de consulta y el carril diferido consultan la disponibilidad antes de solicitar adjunción o enriquecimiento, sin acoplarse a la implementación HTTP ni al gestor en proceso.
- La decisión de degradar, diferir o rechazar pertenece a dominio/aplicación; la infraestructura solo informa residencia, presupuesto y estado de transporte.

## 6. Anclas de la especificación (Entrega A)

| Capa | Ancla prevista | Responsabilidad prevista |
|---|---|---|
| Dominio | `src/domain/models/service_status.py`, `src/domain/ports/llm_engine.py` | Contrato de disponibilidad por rol y razones cerradas, sin ampliar el puerto con lógica de carga |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/adapters/model_lifecycle.py`, `src/infrastructure/config/settings.py` | Evaluación pasiva de residencia/presupuesto antes de activar rol, exclusión mutua y descarga *best-effort* preservadas |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/use_cases/enrich_pending_visual.py`, `src/application/use_cases/ingest_manual.py` | Aplicación del invariante en QA, carril diferido y preflight de ingesta; degradación no destructiva y sin reintentos ciegos |
| Presentación | `src/presentation/ui_state_presenter.py`, `src/presentation/web_app.py` | Exposición del estado por rol y de la degradación sin rutas ni secretos |

## 7. Estrategia de verificación (Entrega B, TDD)

- Con rol visual no residente: ninguna activación síncrona de visión, `defer` o `controlled_reject` con código cerrado y sin inferencia de prueba.
- Con presupuesto de memoria insuficiente: `traceable_degradation`, concurrencia 1 y exclusión mutua intactas.
- Con rol residente: ruta visual y descarga *best-effort* según la configuración vigente, sin regresión en ingesta ni en carril diferido.
- Telemetría: desglose `precheck`/`role_switch`/`queue`/`transport`/`inference`/`fallback`, códigos cerrados, Zero-Log y aislamiento por tenant.
- Sin invocaciones reales a VLM/LLM ni reingestas masivas en la validación unitaria; el perfil validado de razonamiento/contexto/muestreo permanece inalterado.

## 8. Trade-offs y límites

- Añadir una comprobación pasiva antes del turno visual introduce una llamada ligera de estado (`GET /models`, sin inferencia); su coste es despreciable frente a un timeout de ~120 s y evita role switches síncronos infructuosos.
- Si el estado pasivo informa residencia pero LM Studio descarga el modelo entre la comprobación y la petición, subsiste la senda existente `multimodal_rejected` → texto; se registra la causa sin reintento ciego.
- La exclusión mutua en 32 GB RAM/WSL sigue siendo un presupuesto operativo del entorno local: la verificación previene activaciones imposibles, pero no reemplaza la gestión de memoria del servidor de modelos.

## 9. Cierre de la Entrega B (implementación y verificación)

**Diagnóstico raíz confirmado:** `generate_response` entraba en `with self._activate(role, model_name)` sin verificar residencia/presupuesto; cuando solo `qwen3-14b` estaba residente, iniciaba un role switch síncrono hacia `qwen2.5-vl-7b-instruct` que agotaba el presupuesto de lectura (~120 s) y terminaba en `LLMInferenceError` en `phase=vision`.

**Política pura y puerto segregado:** `src/domain/services/vision_readiness.py` (`evaluate_vision_readiness`) implementa los códigos cerrados `vision_role_unavailable`, `vision_role_timeout`, `vision_memory_budget_exceeded`, `vision_switch_deferred` y los resultados `proceed|defer|controlled_reject|traceable_degradation`. `src/domain/ports/vision_readiness.py` (`IVisionReadinessProvider`) segrega la consulta pasiva de estado; `DEFAULT_VISION_ROLE_ESTIMATED_MB = 512` se compara contra `ingest_peak_memory_budget_mb`. `VisionReadinessError(LLMInferenceError)` conserva el `code` cerrado en el gate pasivo de `LocalLLMAdapter` (habilitado cuando hay `settings` y `_memory_budget_mb > 0`). El gate es estrictamente pasivo: `GET /models`, sin `POST`, sin inferencia de prueba, sin descarga ni promoción de artefactos; la exclusión mutua y la descarga *best-effort* de `ModelLifecycleManager` permanecen intactas.

**Integración:** `CompositionRoot` inyecta `readiness_provider=llm`; `OrchestrateAgentUseCase` cachea un único sondeo pasivo por turno, evalúa `_readiness_decision` antes de `_vision_blocked`/`analyze_image`, mantiene `attach_images=(used_tool == "analizar_imagen")` y resuelve `defer`/`controlled_reject`/`traceable_degradation` sin mutar manifiesto ni promover chunks en el carril diferido (`lane="deferred"`). `LLMCallMetrics`, `PhaseTimings` y `TurnTrace` incorporan `precheck_seconds`/`fallback_seconds` (y `vision_outcome` en traza/DTO) separando la verificación pasiva de la inferencia. `web_app.py` expone *Visión* y *Codigo* sin rutas ni secretos.

| Capa | Ancla real | Responsabilidad |
|---|---|---|
| Dominio | `src/domain/services/vision_readiness.py`, `src/domain/ports/vision_readiness.py`, `src/domain/exceptions/core_errors.py`, `src/domain/models/telemetry.py` | Decisión pura no destructiva, puerto segregado, error tipado y desglose temporal |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/composition/root.py` | Verificación pasiva de residencia/presupuesto antes de `_activate`, inyección del proveedor |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/use_cases/enrich_pending_visual.py`, `src/application/dtos/agent_dtos.py` | Gate por turno, degradación no destructiva y carril diferido sin reintentos ciegos |
| Presentación | `src/presentation/web_app.py` | Exposición agregada del resultado visual |
| Pruebas | `tests/unit/domain/test_vision_readiness.py`, `tests/unit/infrastructure/test_local_llm_adapter_vision_readiness.py`, `tests/unit/application/test_orchestrate_agent_sad18.py`, `tests/unit/application/test_enrich_pending_visual_sad18.py` | Política pura, gate pasivo, regresión `attach_images` y carril diferido |

**Verificación funcional (validación secuencial acotada sobre `data/smoke_test` con derivado visual real, sin inferencia VLM/LLM):** `check_vision_readiness` con `post_calls=0`, `vision_available=false`, `memory_budget_mb=512`, `estimated_vision_role_mb=512`, `precheck_seconds≈0.00007 s`; `defer` (`vision_role_unavailable`, `precheck_ms=0.023`, `readiness_gets=1`, `post_calls=0`); `controlled_reject` (`vision_role_unavailable`, `post_calls=0`); `traceable_degradation` (`vision_memory_budget_exceeded` con presupuesto 128 MB, `post_calls=0`). Sin role switch síncrono ni POST en ninguna senda bloqueada; concurrencia efectiva 1 y presupuestos preservados.

Compuertas: `ruff` ✅ · `format` ✅ (160 archivos) · `mypy` ✅ (75 fuentes) · `pytest` ✅ (454/454, 87.01%) · `just gate` ✅.

[[.ai-wiki/00-spec-matrix]]

## 10. Adenda E · Invalidación de rol y salud tras purga de fuentes (SAD-16 §13)

El rechazo pasivo de rol visual (`vision_role_unavailable`, `vision_role_timeout`, `vision_memory_budget_exceeded`, `vision_switch_deferred`) y el breaker del enrutador son estado **volátil de proceso** en `LocalLLMAdapter` / `ModelLifecycleManager`. Si la purga de fuentes y el borrado manual de registros de corrida ocurren sin reiniciar el proceso, ese estado puede sobrevivir y condicionar la re-ingesta (hallazgo funcional del Arquitecto: 492 fragmentos base indexados y `visual_budget_exhausted` solo tras reinicio).

`invalidate_runtime_state(tenant_id)` (`IRuntimeStateInvalidator`, [[.ai-wiki/spec-phase4-a-ingest-integrity]] §13.2) reinicia `_router_breaker`, `_health_ok`/`_health_checked_at`, `_active_role`/`_active_model` y los contadores thread-local del hilo actual, invocado por `ManageSourcesUseCase.clear_all()` a través de `CompositionRoot`. **No** equivale a autorizar visión ni a omitir la comprobación pasiva: tras la invalidación, `check_vision_readiness()` vuelve a consultar `GET /models` en frío y `evaluate_vision_readiness` conserva `controlled_reject`/`defer`/`traceable_degradation`, sin `POST` de prueba, sin role switch síncrono y sin reintento ciego.

[[.ai-wiki/00-spec-matrix]] · [[.ai-wiki/spec-phase4-a-ingest-integrity]]

**Cierre Adenda E (TDD + validación real):** `ModelLifecycleManager.reset()` y `LocalLLMAdapter.invalidate_runtime_state(tenant_id)` reinician breaker, caché de salud, rol/modelo activo y contadores thread-local al ejecutar «Eliminar todas», sin tocar timeouts ni forzar visión. Verificado en el mismo proceso con LM Studio real (SAD-16 §13.4): de `breaker=open`/`active_role=vision` a `breaker=closed`/`active_role=null`, seguido de re-ingesta `committed`/`loaded`/`square`; la política `evaluate_vision_readiness` sigue emitiendo `controlled_reject` sin `POST` cuando el rol vision no está residente.

[[.ai-wiki/00-spec-matrix]]
