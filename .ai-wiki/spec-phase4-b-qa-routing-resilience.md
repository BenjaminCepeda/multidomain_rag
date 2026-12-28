# SAD-17 · Entregas A.2, B.2, C y Adenda D: resiliencia de enrutamiento y diagnóstico en consulta (QA)

Nodo de la orden de estabilización (especificación en Entrega A, implementación TDD en Entrega B, rama `feat/phase4-stabilization-impl` desde `develop` @ `61b8c50`). Adenda D (solo especificación, sin código/pruebas/config): gobernanza diagnóstica objetiva ante agotamiento persistente del enrutador observado en operación secuencial. Especificaciones ancladas: [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase4-a-ingest-integrity]] (SAD-16) y [[.ai-wiki/00-spec-matrix]]. Rama `docs/phase4-stabilization-spec` desde `develop` @ `95a28b1` (reverso de P3.D mergeado, PR #65; SAD-15 **Revertida**).

## 1. Objetivo y diagnóstico sobre la línea base vigente

El caso de uso de orquestación aplica *fail-open* ante fallos del enrutador y publica una causa precisa en la traza (`_router_root_cause`: `router_timeout`, `router_unavailable`, `router_circuit_open`, `router_http_error`, `router_transport_error`, `router_protocol_error`). Sin embargo, la experiencia de consulta sigue siendo ambigua:

1. **Respuesta idéntica para causas distintas:** si el enrutador degrada y el flujo cae a `buscar_manual` sin candidatos, el adaptador devuelve el mismo mensaje de "sin información relevante" que cuando el corpus sí se consultó correctamente y no tenía evidencia. `OutboundResponseDTO` expone `is_degraded` y `error_log`, pero no una causa estructurada de ausencia de evidencia frente a indisponibilidad del enrutador, por lo que la interfaz no puede distinguirlos.
2. **Sin separación de intenciones no documentales:** las consultas meta, de disponibilidad o de capacidades del sistema no están exentas de forma explícita de requerir recuperación documental o evidencia previa, lo que las somete innecesariamente al enrutador y al pipeline de búsqueda.
3. **Presupuestos sin criterio de gobernanza:** los presupuestos vigentes (`llm_router_connect_timeout_seconds=1.5`, `llm_router_read_timeout_seconds=10.0`, `llm_generation_read_timeout_seconds=120.0`, `llm_vision_read_timeout_seconds=120.0`, `llm_queue_timeout_seconds=120.0`, `llm_timeout_seconds=300`) forman una jerarquía acotada por `queue_timeout >= vision_read_timeout` y `max_cooldown <= queue_timeout`, pero el bloqueo rígido `[8, 10] s` del enrutador impedía ajustar la latencia/contención mediante `.env` sin modificar código, y no existía un criterio documental para autorizar ajustes operativos ni para separar la latencia del enrutador de la del resto del turno. La **Adenda C** sustituye ese bloqueo por cotas gobernadas y validadas (§4 y §11).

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

**Criterio de gobernanza (Adenda C, sustituye el bloqueo rígido `[8, 10] s`):**
1. **Configurabilidad con cotas gobernadas:** todos los presupuestos y tiempos de lectura/contención del enrutador se cargan desde variables de entorno mediante `Settings` y se inyectan en `LocalLLMAdapter` a través de `CompositionRoot`, sin literales hardcoded en el adaptador cuando hay configuración. Las cotas superiores/inferiores son `llm_router_connect_timeout_seconds ∈ (0, 30]`, `llm_router_read_timeout_seconds ∈ (0, 60]`, `llm_router_failure_threshold ∈ [1, 20]` y `llm_router_recovery_seconds ∈ [1, 600]`. La ventana de clasificación `llm_router_max_tokens ∈ [32, 48]` permanece acotada porque es una cota del sobre JSON, no un timeout.
2. **INV-B4 (jerarquía gobernada y validada):** `router_connect < router_read`, `router_read < min(effective_generation_read, vision_read)` y `router_read <= queue_timeout`; se preservan además `queue_timeout >= vision_read`, `max_cooldown / 1000 <= queue_timeout` y `cooldown_budget >= max_cooldown`. Cualquier combinación que viole estas cotas se rechaza en la validación de `Settings` antes de construir el grafo de objetos; los errores de validación son mensajes cerrados sin valores sensibles.
3. **No alterar el perfil validado:** razonamiento, contexto, `enable_thinking=False` y muestreo del modelo de consulta se mantienen intactos; ningún ajuste de timeout compensa un role switch no verificado (ver SAD-18). Los valores por defecto y los de `.env` reproducen la jerarquía operativa vigente (`1.5 s` conexión / `10.0 s` lectura de enrutador, `120.0 s` visión/cola, `300 s` texto efectivo, `3` fallos / `60 s` recuperación de *circuit breaker*).
4. **Evidencia exigida para proponer cambios:** distribución de latencia del enrutador (p50/p95/p99), desglose por fase (`connect`, `ttfb`/prefill cuando esté disponible, `transport`, `queue_wait`, `role_activation`, `total`), estado del *circuit breaker*, residencia/rol activo de modelos, tasa de *fail-open* y causa predominante, tasa de `evidence_absent` verificada y correlación con contención de cola, recogida en modo secuencial monousuario y sin inferencia real durante la validación. El paquete mínimo de evidencia es obligatorio antes de aprobar cualquier cambio de cota (ver §12).
5. **Decisión trazable:** cualquier cambio de presupuesto requiere spec registrada en [[.ai-wiki/00-spec-matrix]], bitácora en `MEMORY.md` y validación comparativa antes de fusionarse; los ajustes no pueden hacerse por observación anecdótica de una sola consulta, ni pueden relajar la separación diagnóstica entre agotamiento del enrutador, fallo de recuperación y `evidence_absent` (§3). Un ajuste que solo desplace el corte temporal (p. ej. subir margen de lectura y observar timeout ≈ nuevo margen) se clasifica como evidencia de bloqueo no resuelto (prefill/transporte/carga/contención), no como mejora.

## 5. Fronteras hexagonales e ISP

- La detección de intención, la decisión de exención y la clasificación de la causa primaria son responsabilidad de dominio y aplicación; el adaptador LLM solo aporta métricas y estados de transporte a través del puerto existente, sin conocer categorías de respuesta.
- No se amplían los puertos de recuperación ni de embedding; el contrato de enrutamiento conserva su separación respecto del ciclo de vida de roles y del manifiesto de ingesta.

## 6. Observabilidad Zero-Log y multi-inquilino

- Contadores agregados por categoría exenta, causa primaria, fase degradada y tool efectivo; sin registrar la consulta, el *prompt*, respuestas, hashes crudos, rutas del host ni fragmentos del corpus.
- Todo diagnóstico y toda respuesta respetan el particionamiento por `tenant_id`; una degradación de un tenant nunca contamina la telemetría ni la decisión de otro.

## 7. Anclas de la especificación (Entrega A)

| Capa | Ancla prevista | Responsabilidad prevista |
|---|---|---|
| Dominio | `src/domain/services/visual_intent.py`, `src/domain/models/telemetry.py` | Reglas deterministas de intención exenta y taxonomía cerrada de causas/fases en la traza |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/dtos/agent_dtos.py` | Separación de intenciones, causa primaria diferenciada y contrato de respuesta compatible |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/config/settings.py` | Causas de transporte del enrutador y gobernanza de presupuestos sin cambios por defecto |
| Presentación | `src/presentation/web_app.py`, `src/presentation/ui_state_presenter.py` | Mensajes diferenciados para indisponibilidad frente a ausencia de evidencia, sin exponer diagnósticos internos |

## 8. Estrategia de verificación (Entrega B, TDD)

- Exenciones: consultas `meta`, `availability` y `capabilities` no invocan embedding ni búsqueda; intención visual explícita conserva prioridad.
- Diferenciación: `router_timeout`/`router_unavailable` frente a `evidence_absent` producen estados, códigos y mensajes distintos; `retrieval_error` no se confunde con ausencia real.
- Contrato: compatibilidad de DTOs y traza con los consumidores existentes; propagación de cobertura parcial sin invocar visión en el turno estándar.
- Zero-Log y tenant: ausencia de consulta, *prompt*, payloads, rutas y hashes en logs; aislamiento de contadores entre tenants.
- Presupuestos: validaciones de coherencia vigentes sin modificar defaults ni perfil de muestreo.

## 9. Trade-offs y límites

- El *fail-open* del enrutador se conserva para no bloquear el turno, pero deja de disfrazarse de respuesta documental: la degradación se declara explícitamente.
- Clasificar la exención de forma determinista puede no cubrir formulaciones ambiguas; ante duda, el flujo cae al camino documental estándar, nunca a una respuesta meta incorrecta.
- La gobernanza de presupuestos no sustituye la verificación de residencia del rol visual: ampliar timeouts sin esa verificación solo prolongaría los timeouts de ~120 s.

## 10. Cierre de la Entrega B (implementación y verificación)

**Clasificación pura materializada:** `src/domain/services/query_intent.py` (`classify_exempt_intent`) resuelve `meta`, `availability` y `capabilities` con prioridad absoluta de intención visual/imagen subida (INV-B1) y caída conservadora al flujo documental ante formulaciones ambiguas (§9). Las exenciones responden por `responder_directo` sin invocar enrutador, embedding, recuperación ni generación, con `evidence_state=not_applicable` y `exempt_category` en la respuesta.

**Contrato de respuesta y traza:** `OutboundResponseDTO` y `TurnTrace` exponen `evidence_state` (`present|absent|unknown_degraded|not_applicable`), `degradation_code`, `degraded_phase` y `exempt_category`, conservando `is_degraded`, `used_tool`, `error_log`, `visual_coverage` y `pending_visual_chunks`. El mensaje de fallo de enrutador (`router_timeout` et al., `is_degraded=true`, `degraded_phase=router`) es distinto del de `evidence_absent` (`is_degraded=false`), que a su vez no se confunde con `evidence_present` (`is_degraded=false`). `web_app.py` muestra *Evidencia*, *Categoría*, *Visión* y *Codigo* sin exponer diagnósticos internos.

**Presupuestos (§4):** sin cambios. `.env` conserva `llm_router_connect_timeout_seconds=1.5`, `llm_router_read_timeout_seconds=10.0` (rango `[8,10]`), `llm_generation_read_timeout_seconds=120.0`, `llm_vision_read_timeout_seconds=120.0`, `llm_queue_timeout_seconds=120.0`, `llm_timeout_seconds=300`, `ingest_peak_memory_budget_mb=512`; perfil de razonamiento/contexto/muestreo intacto.

| Capa | Ancla real | Responsabilidad |
|---|---|---|
| Dominio | `src/domain/services/query_intent.py`, `src/domain/models/telemetry.py` | Clasificación determinista de exenciones y campos cerrados de la traza |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/dtos/agent_dtos.py` | Derivación exenta sin presupuesto de recuperación y contrato de respuesta diferenciada |
| Presentación | `src/presentation/web_app.py` | Exposición de estado de evidencia, categoría, visión y código sin secretos |
| Pruebas | `tests/unit/application/test_orchestrate_agent_sad17.py`, `tests/unit/domain/test_query_intent.py` | Exenciones, distinción enrutador/ausencia/presencia y presupuestos |

**Verificación funcional (validación secuencial sobre `data/smoke_test`, sin inferencia real):** `meta`, `availability` y `capabilities` con `router_calls=0`, `embedding_calls=0`, `evidence_state=not_applicable`; `router_timeout` → `evidence_state=unknown_degraded`, `degraded_phase=router`, mensaje distinto de ausencia; `evidence_absent` (`is_degraded=false`) frente a `evidence_present` (`is_degraded=false`); presupuestos intactos.

Compuertas: `ruff` ✅ · `format` ✅ (160 archivos) · `mypy` ✅ (75 fuentes) · `pytest` ✅ (454/454, 87.01%) · `just gate` ✅.

## 11. Adenda C (Entrega C): parametrización del enrutador en `.env`

Rama `feat/phase4-c-router-env-governance` desde `develop` @ `9f5d0de`. Cierra la brecha de la Entrega B: el enrutador disponía de campos tipados en `Settings`, pero `llm_router_read_timeout_seconds` estaba congelado a `[8, 10] s` y `.env` no declaraba las variables del enrutador ni las de lectura/contención alineadas, por lo que cualquier ajuste exigía tocar código.

**Variables de entorno gobernadas (sin secretos):**

| Variable | Cota validada | Default | Rol |
|---|---|---|---|
| `LLM_ROUTER_CONNECT_TIMEOUT_SECONDS` | `(0, 30]` | `1.5` | Conexión del enrutador |
| `LLM_ROUTER_READ_TIMEOUT_SECONDS` | `(0, 60]` y `< min(generación, visión)`, `<= cola` | `10.0` | Lectura del enrutador (reemplaza `[8, 10]`) |
| `LLM_ROUTER_MAX_TOKENS` | `[32, 48]` | `48` | Envolvente JSON de clasificación |
| `LLM_ROUTER_FAILURE_THRESHOLD` | `[1, 20]` | `3` | Contención del *circuit breaker* |
| `LLM_ROUTER_RECOVERY_SECONDS` | `[1, 600]` | `60.0` | Ventana de recuperación del *circuit breaker* |
| `LLM_GENERATION_CONNECT_TIMEOUT_SECONDS` | `> 0` | `3.0` | Conexión de generación textual |
| `LLM_GENERATION_READ_TIMEOUT_SECONDS` | `> 0`, `> router_read` | `120.0` | Lectura de generación textual (si se declara, gobierna sobre el legado; `.env` lo fija en `300.0` para conservar el efectivo vigente) |
| `LLM_VISION_CONNECT_TIMEOUT_SECONDS` | `> 0` | `3.0` | Conexión de visión |
| `LLM_VISION_READ_TIMEOUT_SECONDS` | `> 0` | `120.0` | Lectura de visión |
| `LLM_QUEUE_TIMEOUT_SECONDS` | `> 0`, `>= visión` y `>= router_read` | `120.0` | Contención de cola bajo concurrencia 1 |
| `LLM_TIMEOUT_SECONDS` | `>= 1` | `300` | Presupuesto global legado de texto |

**Anclas materializadas (Adenda C):**

| Capa | Ancla | Responsabilidad |
|---|---|---|
| Configuración | `src/infrastructure/config/settings.py` | Cotas gobernadas, `INV-B4` en `@model_validator`, propiedad tipada `effective_router_timeout_seconds` |
| Infraestructura | `src/infrastructure/adapters/local_llm_adapter.py` | Consumo de `settings.effective_router_timeout_seconds` y presupuestos de *breaker*/generación/cola cargados de `.env`, sin literales en la ruta configurada |
| Composición | `src/infrastructure/composition/root.py` | Inyección única de `Settings` al adaptador LLM (sin cambios de contrato) |
| Entorno | `.env`, `.env.example`, `.ai-wiki/spec-local-environment.md`, `README.md` | Declaración y documentación de variables no sensibles, con la jerarquía validada |
| Pruebas | `tests/unit/infrastructure/test_settings.py`, `tests/unit/infrastructure/test_local_llm_adapter_router_budget.py` | Carga desde entorno, cotas/invariantes rechazadas, inyección en el adaptador y preservación de `router_timeout` vs `evidence_absent` |

**Verificación exigida (TDD Red→Green→Refactor):**
- Valores configurables dentro de cotas (incluidos tiempos distintos de `[8, 10]`) y rechazo de combinaciones incoherentes con mensaje cerrado.
- `LocalLLMAdapter` construido desde `Settings` cargadas de `.env` aplica los timeouts y el *circuit breaker* configurados en la petición HTTP real del adaptador (doble de sesión, sin inferencia real).
- Separación diagnóstica intacta: `router_timeout` → `evidence_state=unknown_degraded`, `degraded_phase=router`, mensaje distinto de `evidence_absent` y de fallo de recuperación (`retrieval_error`/`embedding_error`).
- Invariantes SAD-16 (cuarentena/retención/reanudación) y SAD-18 (concurrencia 1, verificación pasiva, sin role switch síncrono) sin regresión; Zero-Log y particionamiento multi-inquilino preservados.

## 12. Adenda D (brecha operativa observada: agotamiento persistente del enrutador)

Rama de especificación `docs/phase4-d-ingest-router-spec-gaps` desde `develop` @ `77fcecf` (PR #68 mergeado). Cierra la brecha diagnóstica observada en consulta real sin cambios de código/pruebas/configuración en este ciclo.

### 12.1 Evidencia operativa (sin supuestos)

- Turno: `turn_id=fd464a8d97d5453db042dcb1390027fc`.
- Contexto: operación monousuario y secuencial; `qwen3-14b` residente en memoria; `qwen2.5-vl-7b-instruct` no residente.
- Observación: elevar el margen de lectura del enrutador a 20 s solo desplazó el corte a ~20,0 s.
- Resultado observado: `router_timeout`, `degraded=True`, `degraded_phase=router`, `evidence_state=unknown_degraded`, sin candidatos.
- Lectura: ampliar el límite de lectura por observación anecdótica no resolvió el bloqueo; el síntoma es consistente con espera de prefill/transporte/carga o contención previa al primer token útil, no con ausencia de evidencia ni con fallo de recuperación documental.

### 12.2 Invariante de gobernanza diagnóstica (INV-B5)

Antes de autorizar cualquier cambio de cotas del enrutador (`connect/read/max_tokens/failure_threshold/recovery_seconds`) se exige un **paquete mínimo de evidencia objetiva**, capturado en modo secuencial monousuario y con Zero-Log:

| Evidencia mínima | Campo/forma esperada (agregado) | Propósito |
|---|---|---|
| Latencia por fase | `connect`, `ttfb`/prefill (si disponible), `transport`, `queue_wait`, `role_activation`, `total`, `timeout_budget` | Distinguir conexión, espera pre-respuesta, transporte y agotamiento de presupuesto |
| Clasificación de causa | `degradation_code` cerrado (`router_timeout`/`router_unavailable`/`router_circuit_open`/`router_http_error`/`router_transport_error`/`router_protocol_error`) | Separar agotamiento de indisponibilidad/fallo de transporte |
| Estado del disyuntor | estado `closed/open/half-open` agregado, conteo de fallos consecutivos, ventana de recuperación activa | Evitar confundir *circuit open* con timeout primario |
| Residencia de roles/modelos | estado pasivo por rol (`text/vision`), modelo efectivo configurado, sin nombres/rutas sensibles en logs públicos | Confirmar que no hubo role switch visual inadvertido (ver SAD-18) |
| Contexto de ejecución | secuencial/monousuario, concurrencia efectiva, tamaño de prompt/clasificación (solo conteos), sin consulta ni payload | Excluir contención por concurrencia no declarada |
| Resultado de contraste | al menos una corrida base y una con cambio propuesto; delta y criterio de aceptación | Evitar ajuste anecdótico |

**Regla de decisión:** si el timeout observado se desplaza aproximadamente al nuevo margen sin producir decisión útil del enrutador, el cambio se rechaza como "no resolutivo" y se registra como bloqueo de prefill/transporte/carga/contención pendiente de diagnóstico de infraestructura/modelo; no se autoriza un nuevo incremento de margen sin evidencia adicional.

### 12.3 Separación estricta de causas (no regresión)

| Señal | Clasificación | Lo que NO es |
|---|---|---|
| `router_timeout` con corte ≈ presupuesto de lectura | Agotamiento del enrutador (presupuesto/latencia de decisión) | No es `evidence_absent` ni fallo de recuperación |
| `router_unavailable`/`router_transport_error`/`router_http_error` | Indisponibilidad/fallo de transporte del enrutador | No es ausencia documental |
| `retrieval_error`/`embedding_error` | Fallo de recuperación/embedding | No es timeout de enrutador |
| Búsqueda ejecutada sin candidatos admisibles | `evidence_absent` | No es degradación de enrutador |

La respuesta al usuario y la telemetría deben mantener esta separación (SAD-17 §3). El *fail-open* puede enrutar a búsqueda, pero el DTO/traza conserva la degradación del enrutador cuando ocurrió.

### 12.4 Criterios de aceptación (verificación futura)

- Un cambio de `llm_router_read_timeout_seconds` solo se acepta con paquete §12.2 completo, comparación base/cambio y mejora observable (no solo desplazamiento del timeout).
- La traza/log agregado permite distinguir `router_timeout` de `router_circuit_open`, `router_unavailable` y `retrieval_error` sin exponer consulta/prompt/payload.
- Bajo el escenario observado (modelo texto residente, visión no residente, secuencial), la documentación de operación exige confirmar residencia/rol pasiva y no atribuir el timeout a ausencia de evidencia.
- `just gate` verde; Zero-Log y multi-inquilino preservados.

[[.ai-wiki/00-spec-matrix]]

## 13. Adenda D · Precisión v2 (persistencia durable selectiva)

La primera remediación fue retirada con la rama completa; al re-implementar se precisa la política de persistencia del paquete §12.2 para evitar crecimiento durable no gobernado:

- **Grabado durable selectivo:** `FileRouterEvidenceStore` persiste un turno **solo** cuando (a) el turno presenta `degradation_code` de enrutador (paquete diagnóstico del fallo), o (b) el turno corre en modo de contraste explícito (`baseline`/`changed`) para la gobernanza INV-B5. Los turnos sanos sin contraste no escriben registro durable (la traza `ROUTER_EVIDENCE` en log queda como observabilidad pasiva no durable).
- El resto del contrato §12.2/§12.3 se mantiene sin cambios: captura por fase frente a presupuesto, causa cerrada, disyuntor agregado, residencia pasiva sin conmutación, contexto secuencial monousuario, `classify_router_contrast` que rechaza desplazamientos de timeout (`rejected_timeout_shifted`) y acepta solo recuperación observable de decisión (`decision_recovered`), Zero-Log por construcción y particionamiento estricto por tenant.

| Capa | Ancla prevista v2 |
|---|---|
| Dominio | `src/domain/models/router_diagnostics.py`, `src/domain/services/router_evidence_policy.py`, `src/domain/ports/router_diagnostics.py` |
| Infraestructura | `src/infrastructure/persistence/router_diagnostics.py`, `src/infrastructure/adapters/local_llm_adapter.py`, `src/infrastructure/composition/root.py` |
| Aplicación | `src/application/use_cases/orchestrate_agent.py`, `src/application/dtos/agent_dtos.py` |
| Pruebas | `tests/unit/domain/test_router_diagnostics.py`, `tests/unit/infrastructure/test_router_diagnostics_persistence.py`, `tests/unit/infrastructure/test_local_llm_adapter_router_diagnostics.py`, `tests/unit/application/test_orchestrate_agent_router_evidence.py` (turno sano ⇒ sin registro durable; turno degradado/contraste ⇒ persistido) |

[[.ai-wiki/00-spec-matrix]]

### 13.1 Implementación y validación funcional v2 (cierre TDD)

**Anclas efectivas (bidireccionales):** `src/domain/models/router_diagnostics.py` (`RouterTurnEvidence`, `RouterTelemetrySnapshot`, `RouterPhaseLatency`, `RouterBreakerState`, `RoleResidencySnapshot`, `RouterContrastDecision`, taxonomías cerradas), `src/domain/services/router_evidence_policy.py` (`validate_evidence_package`, `classify_router_contrast` con `rejected_timeout_shifted`), `src/domain/ports/router_diagnostics.py` (ISP: `IRouterTelemetryProvider`, `IRouterEvidenceRecorder`, `IRouterEvidenceReader`), `src/infrastructure/persistence/router_diagnostics.py` (`FileRouterEvidenceStore` JSONL append-only + fsync por tenant), `src/infrastructure/adapters/local_llm_adapter.py` (`_CircuitBreaker.snapshot`, `router_telemetry_snapshot`, contadores pasivos de residencia y `router_latency` thread-local), `src/infrastructure/config/settings.py` (`router_contrast_mode`, `router_contrast_configuration_code`), `src/application/use_cases/orchestrate_agent.py` (`_capture_router_evidence`, log `ROUTER_EVIDENCE`), `src/application/dtos/agent_dtos.py` (`router_evidence`), `src/infrastructure/composition/root.py`.

**Pruebas:** `tests/unit/domain/test_router_diagnostics.py`, `tests/unit/infrastructure/test_router_diagnostics_persistence.py`, `tests/unit/infrastructure/test_local_llm_adapter_router_diagnostics.py`, `tests/unit/application/test_orchestrate_agent_router_evidence.py` (6 turnos: degradado persistido, sano sin persistencia, sano en contraste persistido, rechazo de desplazamiento de timeout, separación de `evidence_absent`/`retrieval_error`).

**Validación funcional real (LM Studio `http://172.24.224.1:1235/v1`, `qwen3-14b` / `qwen2.5-vl-7b-instruct`, entorno aislado):**

- Turno con presupuesto gobernado de 20 s: `router_timeout` a `transport_ms=20007.2` frente a `budget_ms=20000.0` con `decision_produced=false`; reproduce el hallazgo original y confirma que la causa es agotamiento del enrutador, **no** `evidence_absent` ni fallo de recuperación.
- `ROUTER_EVIDENCE` completo en log y JSONL particionado por tenant (`connect_ms`, `ttfb_ms`, `transport_ms`, `total_ms`, `budget_ms`, `prompt_chars`, `payload_bytes`, `breaker_state`, `breaker_failures`, `recovery_active`, `residency`, `sequential=true`, `single_tenant=true`, `effective_concurrency=1`). Residencia pasiva observada `text_resident=true`, `vision_resident=true`, `passive_checks=1`, `role_switches=0`.
- Tras 3 fallos consecutivos: `breaker_state=open`, `breaker_recovery=true`, `breaker_recovery_s=60.0` (sin reintentos ni inferencia adicional).
- **Contraste base/cambio en entorno real:** el cambio de cota no fue aceptado; el servidor devolvió HTTP 500 intermitente (`Model is unloaded` / `Internal Server Error`) tras el timeout, por lo que `classify_router_contrast` dictaminó `inconclusive` (nunca `accepted`). La regla `rejected_timeout_shifted` frente a desplazamiento de margen queda demostrada de forma determinista en `test_base_vs_shifted_timeout_contrast_is_rejected_as_non_resolutive`. **Bloqueo de infraestructura pendiente divulgado:** sin evidencia de recuperación observable ni estabilidad del modelo en LM Studio no se autoriza incrementar `llm_router_read_timeout_seconds`.
- **Auditoría Zero-Log:** consultas marcadas (`ALFA_9941`, `BETA_7742`), texto de consulta y nombres de modelo/servidor ausentes de `ROUTER_EVIDENCE`, `ROUTER_FALLBACK`, `LLM_TRACE` y del JSONL durable.

[[.ai-wiki/00-spec-matrix]]
