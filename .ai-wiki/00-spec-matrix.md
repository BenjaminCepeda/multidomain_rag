# 00 · Matriz de Especificaciones (SAD Registry)

Matriz de trazabilidad obligatoria definida en `AGENTS.md`. Toda modificación de código debe estar anclada aquí **antes** de ejecutarse. Esta matriz es el índice de la línea base del levantamiento técnico del proyecto legacy.

| ID | Nodo SAD | Estado | Tipo | Alcance | Anclas de código | Verificación |
|---|---|---|---|---|---|---|
| SAD-00 | [[.ai-wiki/00-spec-matrix]] | Activada | Índice / gobernanza | Registro de specs, convención de enlaces y estado de compuertas | `AGENTS.md` | `maas sync .ai-wiki` |
| SAD-01 | [[.ai-wiki/spec-legacy-baseline]] | Ratificada | SAD de estado actual | Arquitectura hexagonal real, capacidades, capas y flujos vigentes | `src/**`, `main.py` | `ruff`, `mypy`, `pytest` |
| SAD-02 | [[.ai-wiki/spec-architecture-target]] | Histórica / objetivo | SAD objetivo v1.0.0 | Estado deseado y hoja de ruta de refactoring (secciones 1–7, 10–13 vigentes; 8–9 desactualizadas) |`src/**` (referencia) | Revisión arquitectónica |
| SAD-03 | [[.ai-wiki/spec-contracts-schemas]] | Ratificada | Contratos y esquemas (Contract-First) | Puertos, VOs, DTOs, errores, esquema Qdrant y contrato LLM | `src/domain/ports/**`, `src/domain/models/**`, `src/application/dtos/**`, `src/infrastructure/adapters/qdrant_adapter.py` | `mypy --strict` |
| SAD-04 | [[.ai-wiki/spec-multimodal-flows]] | Ratificada | Flujos | Ingesta, recuperación textual, evidencia visual, imagen subida, audio y purga de fuentes | `src/application/use_cases/**`, `src/infrastructure/adapters/**`, `src/presentation/web_app.py` | `pytest` |
| SAD-05 | [[.ai-wiki/spec-testing-quality]] | Ratificada (>=80%) | Calidad y pruebas | Inventario de pruebas, umbrales, resultado de compuertas y cobertura | `pyproject.toml`, `justfile`, `tests/**` | `uv run --no-sync python -m pytest` |
| SAD-06 | [[.ai-wiki/spec-technical-debt]] | Abierta (D-01 cerrada) | Deuda técnica | Inventario D-01…D-18 con evidencia y remediación propuesta | `src/**`, `pyproject.toml` | Revisión en cada PR |
| SAD-07 | [[.ai-wiki/spec-local-environment]] | Ratificada | Entorno / estación local | Python 3.13, `uv`, LM Studio, Qdrant local, caché HF, ffmpeg y presupuestos de recursos | `.env`, `pyproject.toml`, `data/**`, `.qdrant_data/**` | Ejecución local |
| SAD-08 | [[.ai-wiki/spec-adr-observed]] | Ratificada | Decisiones observadas | ADR/OBS derivados del código en ejecución y divergencias vs. SAD objetivo | `src/**` | Revisión arquitectónica |

## 1. Convención de enlaces

- **Entre nodos:** `wikilink` con doble corchete (el ID es `.ai-wiki/` + el nombre del archivo `.md` sin extensión). Todos los nodos enlazan de vuelta a [[.ai-wiki/00-spec-matrix]], por lo que `maas check` reporta ciclos **por diseño** (wiki bidireccional). No hay enlaces colgantes ni nodos aislados.
- **Entre código y especificación:** cada módulo anclado lleva un comentario `Spec anchor:` seguido del wikilink del nodo; cada nodo SAD incluye su tabla de `Anclas de código`. La dirección código → spec se mantiene en el comentario y la dirección spec → código en la tabla.
- **Sin Markdown disperso:** el único `.md` fuera de `.ai-wiki/` es `README.md` (documentación para humanos) y `AGENTS.md` (gobernanza). La SAD raíz fue migrada a [[.ai-wiki/spec-architecture-target]].

## 2. Estado de compuertas (línea base, rama `docs/legacy-architecture-baseline`)

| Compuerta | Comando | Resultado |
|---|---|---|
| Lint | `uv run --no-sync ruff check .` | ✅ `All checks passed!` |
| Formato | `uv run --no-sync ruff format --check .` | ✅ `67 files already formatted` |
| Tipado | `uv run --no-sync python -m mypy` | ✅ `Success: no issues found in 46 source files` |
| Pruebas + cobertura | `uv run --no-sync python -m pytest` | ✅ **177/177 pruebas pasan**, cobertura `83.09% >= 80%` (D-01 cerrada en `feat/test-coverage-80`) |

Decisión del Arquitecto (2026-12-17, rama anterior): se documentó la brecha D-01. Cierre (2026-12-17, `feat/test-coverage-80`): cobertura elevada a 83.09% con 30 pruebas nuevas; D-01 cerrada. Ver [[.ai-wiki/spec-testing-quality]] y [[.ai-wiki/spec-technical-debt]].

## 3. Regla de cambio

1. Crear rama desde `develop` (`docs/`, `feat/`, `fix/`, `chore/`).
2. Crear/actualizar el nodo SAD correspondiente y registrarlo en esta matriz.
3. Escribir/ajustar pruebas primero (TDD Red→Green→Refactor).
4. Ejecutar las cuatro compuertas con `uv --no-sync`.
5. Sincronizar `maas` y actualizar `MEMORY.md` (+ `README.md` si aplica).
6. `push` de la rama; el Arquitecto crea y fusiona el PR.

## 4. Navegación

[[.ai-wiki/spec-legacy-baseline]] · [[.ai-wiki/spec-architecture-target]] · [[.ai-wiki/spec-contracts-schemas]] · [[.ai-wiki/spec-multimodal-flows]] · [[.ai-wiki/spec-testing-quality]] · [[.ai-wiki/spec-technical-debt]] · [[.ai-wiki/spec-local-environment]] · [[.ai-wiki/spec-adr-observed]]
