# SAD-17 · Entrega A.2: resiliencia de enrutamiento y diagnóstico en consulta (QA)

Nodo de la orden de estabilización (Entrega A, solo especificación). Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase4-a-ingest-integrity]] (SAD-16) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 **Revertida**).

## 1. Objetivo y diagnóstico sobre la línea base vigente

El caso de uso de orquestación aplica *fail-open* ante fallos del enrutador y publica una causa precisa en la traza (`_router_root_cause`: `router_timeout`, `router_unavailable`, `router_circuit_open`, `router_http_error`, `router_transport_error`, `router_protocol_error`). Sin embargo, la experiencia de consulta sigue siendo ambigua:

1. **Respuesta idéntica para causas distintas:** si el enrutador degrada y el flujo cae a `buscar_manual` sin candidatos, el adaptador devuelve el mismo mensaje de "sin información relevante" que cuando el corpus sí se consultó correctamente y no tenía evidencia. `OutboundResponseDTO` expone `is_degraded` y `error_log`, pero no una causa estructurada de ausencia de evidencia frente a indisponibilidad del enrutador, por lo que la interfaz no puede distinguirlos.
2. **Sin separación de intenciones no documentales:** las consultas meta, de disponibilidad o de capacidades del sistema no están exentas de forma explícita de requerir recuperación documental o evidencia previa, lo que las somete innecesariamente al enrutador y al pipeline de búsqueda.
3. **Presupuestos sin criterio de gobernanza:** los presupuestos vigentes (`llm_router_connect_timeout_seconds=1.5`, `llm_router_read_timeout_seconds=10.0` con rango `[8, 10]`, `llm_generation_read_timeout_seconds=120.0`, `llm_vision_read_timeout_seconds=120.0`, `llm_queue_timeout_seconds=120.0`, `llm_timeout_seconds=300`) forman una jerarquía acotada por `queue_timeout >= vision_read_timeout` y `max_cooldown <= queue_timeout`, pero no existe un criterio documental para autorizar ajustes operativos ni para separar la latencia del enrutador de la del resto del turno.

## 2. Separación de intenciones exentas de recuperación

Se definen **categorías exentas**, resueltas sin recuperación documental, sin evidencia visual y sin exigir disponibilidad del índice:

| Categoría | Alcance | Comportamiento del turno |
|---|---|---|
| `meta` | Saludos, agradecimientos, ayuda de uso, aclaraciones de formato o instrucciones sin contenido documental | `used_tool=responder_directo`, sin embedding, sin búsqueda vectorial, sin adjunción de imágenes; presupuesto de generación acotado |
| `availability` | Estado operativo del servicio, disponibilidad por rol o residencia de modelos | Se responde desde el estado pasado del servicio, sin inferencia de prueba, sin cambiar de rol y sin búsqueda documental |
| `capabilities` | Qué tipos de consulta, formatos o modalidades admite el sistema | Respuesta declarativa desde el contrato de capacidades, sin recuperación ni visión |

**Reglas de prioridad e invariantes:**
- **INV-B1:** la intención visual explícita detectada por el clasificador determinista tiene prioridad sobre la exención; una exención nunca suprime una petición de análisis visual ni el escalado a evidencia visual existente.
- **INV-B2:** una categoría exenta jamás reporta `evidence_absent` ni degrada por fallo de recuperación, porque no ejecuta recuperación.
- **INV-B3:** la decisión de exención es auditable en la traza mediante una etiqueta cerrada de categoría y el tool efectivo, sin exponer el texto del usuario.

## 3. Taxonomía cerrada de fallos observables y contrato de respuesta

Los resultados del turno se clasifican en tres planos ortogonales y **mutuamente excluyentes** en la causa primaria:

| Causa primaria | Plano | Condición | Diferenciación observable |
|---|---|---|---|
| `evidence_present` | Éxito | Recuperación saneada con candidatos admisibles | Respuesta con citas/evidencia y `is_degraded=false` |
| `evidence_absent` | Ausencia real | embedding y búsqueda ejecutados sin error, sin candidatos sobre umbral o todos descartados por política | Mensaje de ausencia documental; `evidence_state=absent`; `is_degraded=false`; no imputable al enrutador |
| `router_timeout`, `router_unavailable`, `router_circuit_open`, `router_http_error`, `router_transport_error`, `router_protocol_error` | Enrutador | `get_orchestrator_decision` falla y el turno aplica *fail-open* | `is_degraded=true`, `degraded_phase=router`, `degradation_code` cerrado; el mensaje declara indisponibilidad del enrutador, **nunca** ausencia de evidencia |
| `retrieval_error`, `embedding_error` | Recuperación | Fallo de transporte o infraestructura al consultar el repositorio vectorial o al embedder | `is_degraded=true`, `degraded_phase=retrieval|embedding`, causa distinta de `evidence_absent` |
| `vision_*` | Visión | Causas gobernadas por [[.ai-wiki/spec-phase4-c-visual-role-lifecycle]] | `degraded_phase=vision`, preservando la distinción frente a enrutador y evidencia |

**Contrato de respuesta y telemetría:**
- `OutboundResponseDTO` debe poder expresar `evidence_state` (`present|absent|unknown_degraded`), `degradation_code` cerrado y `degraded_phase` (`router|embedding|retrieval|vision|none`), manteniendo compatibilidad con `is_degraded`, `used_tool`, `error_log`, `visual_coverage` y `pending_visual_chunks`.
- Los textos entregados al usuario para `evidence_absent` y para degradación del enrutador son **distintos** y no atribuyen al corpus una falla de transporte ni atribuyen al enrutador una ausencia real de evidencia.
- `TurnTrace` y los eventos agregados publican fase, categoría y código cerrado junto con duraciones y contadores, sin *prompts*, consultas, rutas ni contenido documental.
- La cobertura visual parcial de P3.B y la degradación de visión se propagan sin confundirse con `evidence_absent`.

## 4. Gobernanza de presupuestos de enrutamiento

**Criterio de revisión antes de cualquier ajuste operativo:**
1. **Preservar la jerarquía validada:** el presupuesto de lectura del enrutador permanece estrictamente inferior al de generación/visión, y la cola cubre como mínimo el presupuesto de visión (`llm_queue_timeout_seconds >= llm_vision_read_timeout_seconds`, `ingest_adaptive_cooldown_max_ms / 1000 <= llm_queue_timeout_seconds`, `ingest_adaptive_cooldown_budget_ms >= ingest_adaptive_cooldown_max_ms`). El rango actual del enrutador (`[8, 10] s` de lectura) y los valores vigentes `.env` (`120.0 s` visión/cola, `300 s` texto) no se modifican en esta entrega.
2. **No alterar el perfil validado:** razonamiento, contexto y muestreo del modelo de consulta se mantienen intactos; ningún ajuste de timeout compensa un role switch no verificado (ver SAD-18).
3. **Evidencia exigida para proponer cambios:** distribución de latencia del enrutador (p50/p95), tasa de *fail-open* y causa predominante, tasa de `evidence_absent` verificada y correlación con contención de cola, recogida en modo secuencial y sin inferencia real durante la Entrega A.
4. **Decisión trazable:** cualquier cambio de presupuesto requiere spec registrada en [[.ai-wiki/00-spec-matrix]], bitácora en `MEMORY.md` y validación comparativa antes de fusionarse; los ajustes no pueden hacerse por observación anecdótica de una sola consulta.

## 5. Fronteras hexagonales e ISP

- La detección de intención, la decisión de exención y la clasificación de la causa primaria son responsabilidad de dominio y aplicación; el adaptador LLM solo aporta métricas y estados de transporte a través del puerto existente, sin conocer categorías de respuesta.
- No se amplían los puertos de recuperación ni de embedding; el contrato de enrutamiento conserva su separación respecto del ciclo de vida de roles y del manifiesto de ingesta.

## 6. Observabilidad Zero-Log y multi-inquilino

- Contadores agregados por categoría exenta, causa primaria, fase degradada y tool efectivo; sin registrar la consulta, el *prompt*, respuestas, hashes crudos, rutas del host ni fragmentos del corpus.
- Todo diagnóstico y toda respuesta respetan el particionamiento por `tenant_id`; una degradación de un tenant nunca contamina la telemetría ni la decisión de otro.

## 7. Anclas previstas (sin modificación de código en esta entrega)

| Capa | Ancla prevista | Responsabilidad prevista |
|---|---|---|
| Dominio | `src/domain/services/visual_intent.py`, `src/domain/models/telemetry.py` | Reglas deterministas de intención exenta y taxonomía cerrada de causas/fases en la traza |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/dtos/agent_dtos.py` | Separación de intenciones, causa primaria diferenciada y contrato de respuesta compatible |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/config/settings.py` | Causas de transporte del enrutador y gobernanza de presupuestos sin cambios por defecto |
| Presentación | `src/presentation/web_app.py`, `src/presentation/ui_state_presenter.py` | Mensajes diferenciados para indisponibilidad frente a ausencia de evidencia, sin exponer diagnósticos internos |

## 8. Estrategia de verificación prevista (Entrega B, TDD)

- Exenciones: consultas `meta`, `availability` y `capabilities` no invocan embedding ni búsqueda; intención visual explícita conserva prioridad.
- Diferenciación: `router_timeout`/`router_unavailable` frente a `evidence_absent` producen estados, códigos y mensajes distintos; `retrieval_error` no se confunde con ausencia real.
- Contrato: compatibilidad de DTOs y traza con los consumidores existentes; propagación de cobertura parcial sin invocar visión en el turno estándar.
- Zero-Log y tenant: ausencia de consulta, *prompt*, payloads, rutas y hashes en logs; aislamiento de contadores entre tenants.
- Presupuestos: validaciones de coherencia vigentes sin modificar defaults ni perfil de muestreo.

## 9. Trade-offs y límites

- El *fail-open* del enrutador se conserva para no bloquear el turno, pero deja de disfrazarse de respuesta documental: la degradación se declara explícitamente.
- Clasificar la exención de forma determinista puede no cubrir formulaciones ambiguas; ante duda, el flujo cae al camino documental estándar, nunca a una respuesta meta incorrecta.
- La gobernanza de presupuestos no sustituye la verificación de residencia del rol visual: ampliar timeouts sin esa verificación solo prolongaría los timeouts de ~120 s.

[[.ai-wiki/00-spec-matrix]]
