# SAD-18 · Entrega A.3: ciclo de vida y exclusión mutua del rol visual

Nodo de la orden de estabilización (Entrega A, solo especificación). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase3-p3c-contention]] (SAD-14), [[.ai-wiki/spec-phase4-b-qa-routing-resilience]] (SAD-17) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 **Revertida**).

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

## 6. Anclas previstas (sin modificación de código en esta entrega)

| Capa | Ancla prevista | Responsabilidad prevista |
|---|---|---|
| Dominio | `src/domain/models/service_status.py`, `src/domain/ports/llm_engine.py` | Contrato de disponibilidad por rol y razones cerradas, sin ampliar el puerto con lógica de carga |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/adapters/model_lifecycle.py`, `src/infrastructure/config/settings.py` | Evaluación pasiva de residencia/presupuesto antes de activar rol, exclusión mutua y descarga *best-effort* preservadas |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/use_cases/enrich_pending_visual.py`, `src/application/use_cases/ingest_manual.py` | Aplicación del invariante en QA, carril diferido y preflight de ingesta; degradación no destructiva y sin reintentos ciegos |
| Presentación | `src/presentation/ui_state_presenter.py`, `src/presentation/web_app.py` | Exposición del estado por rol y de la degradación sin rutas ni secretos |

## 7. Estrategia de verificación prevista (Entrega B, TDD)

- Con rol visual no residente: ninguna activación síncrona de visión, `defer` o `controlled_reject` con código cerrado y sin inferencia de prueba.
- Con presupuesto de memoria insuficiente: `traceable_degradation`, concurrencia 1 y exclusión mutua intactas.
- Con rol residente: ruta visual y descarga *best-effort* según la configuración vigente, sin regresión en ingesta ni en carril diferido.
- Telemetría: desglose `precheck`/`role_switch`/`queue`/`transport`/`inference`/`fallback`, códigos cerrados, Zero-Log y aislamiento por tenant.
- Sin invocaciones reales a VLM/LLM ni reingestas masivas en la validación unitaria; el perfil validado de razonamiento/contexto/muestreo permanece inalterado.

## 8. Trade-offs y límites

- Añadir una comprobación pasiva antes del turno visual introduce una llamada ligera de estado (`GET /models`, sin inferencia); su coste es despreciable frente a un timeout de ~120 s y evita role switches síncronos infructuosos.
- Si el estado pasivo informa residencia pero LM Studio descarga el modelo entre la comprobación y la petición, subsiste la senda existente `multimodal_rejected` → texto; se registra la causa sin reintento ciego.
- La exclusión mutua en 32 GB RAM/WSL sigue siendo un presupuesto operativo del entorno local: la verificación previene activaciones imposibles, pero no reemplaza la gestión de memoria del servidor de modelos.

[[.ai-wiki/00-spec-matrix]]
