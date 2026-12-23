# SAD-15 · Fase P3.D: filtrado de logos de plantilla en la evidencia visual

Nodo de la orden P3.D. Especificaciones ancladas: [[.ai-wiki/spec-multimodal-flows]], [[.ai-wiki/spec-contracts-schemas]], [[.ai-wiki/spec-local-environment]], [[.ai-wiki/spec-phase3-p3b-decoupled-visual]] (SAD-13), [[.ai-wiki/spec-phase3-p3c-contention]] (SAD-14) y [[.ai-wiki/00-spec-matrix]]. Rama `feat/phase3-p3d-template-logo-filter` desde `develop` @ `6018278` (P3.C mergeado, PR #63).

## 1. Objetivo y diagnóstico

En consultas sobre diagramas técnicos, la galería visual puede mezclar figuras analíticas válidas con logos institucionales o de plantilla repetidos en muchas páginas del mismo documento. La deduplicación existente por hash colapsa repeticiones, pero no distingue una plantilla recurrente de un diagrama reutilizado, y no pondera la cobertura de páginas del documento.

P3.D añade una regla de recurrencia por cobertura de páginas, configurable por entorno y con señales corroborativas, que descarta plantillas de la evidencia analítica sin borrar figuras técnicas reutilizadas ni alterar las políticas de QA de solo texto.

## 2. Invariantes de dominio

- **Identidad acotada:** los activos se agrupan por identidad normalizada (digest exacto primero; equivalencia perceptual acotada solo si está disponible), estrictamente aislada por tenant y por documento/fuente. Una misma imagen en documentos distintos no comparte grupo.
- **Recurrencia por páginas distintas:** para cada grupo se calcula `páginas_distintas_con_la_imagen / total_páginas_documento`. Varias apariciones en la misma página cuentan como una sola página. El denominador es el total de páginas del documento, no el número de fragmentos recuperados.
- **Umbral por entorno:** la fracción exigida pertenece a `(0, 1]` y se configura por variable de entorno; existe además un piso mínimo de páginas distintas para que documentos cortos o secciones pequeñas no disparen la regla.
- **Señal compuesta, nunca borrado automático:** superar el umbral y el piso convierte al grupo en *candidato a plantilla*. Solo se excluye si además hay corroboración no analítica: clasificación decorativa, franja recurrente de encabezado/pie (posición vertical relativa a la página) o escala reducida. Un diagrama técnico reutilizado que no coincide con esas señales se conserva.
- **Excepción por intención:** si la consulta apunta explícitamente a portada, autoría, identidad institucional, escudo o logo, la regla no excluye y se informa la excepción.
- **Origen del denominador:** si un documento no expone su total de páginas, la regla no excluye (degradación segura) y se contabiliza como páginas desconocidas; nunca se infiere un denominador del fragmento recuperado.
- **Deduplicación final:** la galería se deduplica por identidad de análisis antes de entregarse a la interfaz, preservando el orden de relevancia y el tope multimodal.
- **Políticas de QA intactas:** el turno estándar de solo texto sigue sin adjuntar imágenes crudas ni invocar visión; el filtro solo afecta a la galería de evidencia.

## 3. Puertos y fronteras (ISP)

La selección de evidencia pertenece al caso de uso de orquestación; el cálculo de recurrencia, señales y deduplicación es un servicio puro de dominio sin transporte, sistema de archivos ni infraestructura. La metadata dimensional y el total de páginas provienen de los fragmentos persistidos por la extracción. La consulta de cobertura visual de P3.B conserva su puerto y no se acopla a esta regla.

## 4. Capas y componentes (comportamiento)

| Capa | Responsabilidad | Spec anchor |
|---|---|---|
| Extracción | Propagar total de páginas del documento y geometría vertical del activo (posición relativa) en la metadata de los fragmentos, sin rutas nuevas ni contenido adicional | [[.ai-wiki/spec-multimodal-flows]] |
| Dominio | Agrupar por tenant/documento/identidad, calcular cobertura de páginas distintas, aplicar piso y umbral, evaluar corroboración compuesta, excepción por intención y deduplicación final con contadores cerrados | [[.ai-wiki/spec-contracts-schemas]] |
| Aplicación | Construir las ocurrencias desde la selección semántica existente, invocar la regla y emitir evidencia filtrada y resumen Zero-Log | [[.ai-wiki/spec-multimodal-flows]] |
| Configuración | Exponer por entorno la fracción de cobertura, el piso de páginas, la escala reducida y el interruptor de la regla | [[.ai-wiki/spec-local-environment]] |

## 5. Observabilidad y Zero-Log

Contadores agregados por motivo cerrado: grupos evaluados, grupos candidatos, grupos excluidos por plantilla, descartes por ratio de plantilla, descartes por decorativo, descartes por deduplicación, descartes por tenant y documentos con total de páginas desconocido. Sin rutas del host, hashes crudos, payloads, prompts ni contenido documental.

## 6. Trade-offs y degradación

- La equivalencia perceptual es opcional: sin ella, variantes visualmente equivalentes con bytes distintos no se agrupan; se documenta como límite y no se degrada la regla exacta.
- El total de páginas depende de que la extracción lo propague; sin él, la regla se abstiene y la galería conserva su comportamiento previo.
- La corroboración por escala reducida puede excluir una figura técnica pequeña reutilizada en muchas páginas; la excepción por intención y la exigencia simultánea de ratio y piso acotan el falso positivo.
- El filtro no elimina activos del disco ni del índice: solo los excluye de la galería de evidencia.

## 7. Estrategia TDD y compuertas

- **Dominio:** ratio con páginas distintas en documentos de distinta longitud; piso mínimo; exclusión compuesta vs. conservación de diagrama reutilizado; excepción por intención; deduplicación final; denominador desconocido; partición por tenant.
- **Aplicación:** galería final filtrada, deduplicada y resumen Zero-Log; política de QA de solo texto y no reenvío de imágenes crudas intacta.
- **Extracción:** metadata de total de páginas y geometría relativa presente y correcta.
- **Compuertas:** `ruff check`, `ruff format --check`, `mypy`, `pytest` con cobertura >= 80 % y `just gate`; `maas sync`/`check` y verificación de ausencia de bases locales huérfanas.

## 8. No-goals

- Sin reingestas masivas ni inferencia real contra VLM/LLM.
- Sin cambios al perfil validado del modelo de consulta.
- Sin invocaciones automáticas de visión en el turno estándar de QA.

## 9. Evidencia de cierre y compuertas

| Compuerta | Resultado |
|---|---|
| `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| `uv run --no-sync ruff format --check .` | ✅ `149 files already formatted` |
| `uv run --no-sync python -m mypy` | ✅ `Success: no issues found in 72 source files` |
| `uv run --no-sync python -m pytest -q` | ✅ `415 passed, 6 warnings`, cobertura **86.66% >= 80%** |
| `just gate` | ✅ `Gate estructural completo en verde.` |
| `maas sync .ai-wiki` / `maas check` | ✅ 16 nodos sincronizados; 0 colgantes y 0 aislados (ciclos intencionales) |
| Bases locales residuales | ✅ Ausencia confirmada de `maas-memory.sqlite3*` en el repositorio |

Pruebas P3.D: `tests/unit/domain/test_visual_template_filter.py` (ratio sobre páginas distintas en documentos de distinta longitud, piso mínimo, conservación de diagrama reutilizado, corroboración por escala/franja/decorativo, excepción por intención, aislamiento por tenant, deduplicación final, denominador desconocido y taxonomía cerrada), `tests/unit/application/test_orchestrate_agent_p3d.py` (galería filtrada, resumen Zero-Log, excepción de identidad, tenant ajeno, páginas desconocidas y política de QA de solo texto sin adjuntar imágenes) y `tests/unit/infrastructure/test_pymupdf_adapter.py` (propagación de total de páginas y geometría vertical).

## 10. Hallazgos y decisiones de implementación

- La identidad exacta ya estaba disponible por los digests de imagen y derivado de visión de la metadata; no fue necesario calcular hashes nuevos en QA. La equivalencia perceptual queda fuera (opcional) y se documenta como límite.
- El total de páginas y la geometría vertical no se propagaban: se añaden desde la extracción (conteo de páginas del documento, alto de página y banda superior/inferior del activo). Fragmentos legados sin estos datos no se excluyen y se contabilizan como páginas desconocidas.
- La deduplicación previa por hash colapsaba apariciones antes de medir recurrencia; ahora se agrupan todas las apariciones por tenant/documento/identidad, se decide la plantilla y recién entonces se deduplica la galería final por identidad de análisis.
- Los fragmentos visuales decorativos ya se excluyen aguas arriba; la regla compuesta reevalúa la clasificación decorativa para grupos provenientes del fallback textual.
- Un diagrama técnico reutilizado con alta cobertura se conserva si no hay señal corroborativa de plantilla; la excepción por intención cubre consultas de portada, autoría o identidad institucional.
- El filtro no borra activos del disco ni del índice: solo los excluye de la galería de evidencia, preservando las políticas de solo texto y no reenvío de imágenes crudas.
