# AGENTS.md - Guía de Gobernanza Operativa para Agentes Autónomos

Este repositorio opera bajo estrictas políticas de gobernanza técnica, **Arquitectura Hexagonal**, **Spec-Anchored Development (SAD)**, **Test-Driven Development (TDD)**, estándar **OpenAPI (Contract-First)** cuando aplique, **LLM Wiki (Patrón Karpathy)** con el CLI local de **MaaS (Memory as a Service)**, **Gitflow** y validación local con `uv`.

---

## 1. Rutina Obligatoria Antes de Cada Iteración

Antes de inspeccionar código masivamente o escribir cambios:

1. Consulta el estado y contexto en `MEMORY.md` y en `.ai-wiki/` usando el CLI de `maas` (`query search`, `query list`, `query get`, `query links`).
2. Verifica que exista y esté registrada en `.ai-wiki/00-spec-matrix.md` la especificación correspondiente al cambio.
3. Sigue Gitflow estricto, confirma que trabajas sobre una rama creada desde `develop` (nunca sobre `develop`).

## 2. Directrices de Gobernanza y Desarrollo

- **Patrones y Buenas Prácticas:** En este proyecto que utiliza `Arquitectura Hexagonal`, aplica consistentemente patrones de diseño de software, principios SOLID, seguridad y  resiliencia, UX/UI, estricto Gitflow.

- **Spec-Anchored Development (SAD):** Prohibido modificar código fuente sin spec previa en `.ai-wiki/` registrada en `.ai-wiki/00-spec-matrix.md`, con `[[wikilinks]]` bidireccionales entre código y especificación. La wiki es la fuente de verdad; no se crean `.md` dispersos en otros directorios, en caso de existir deben ser unificados según las instrucciones.
- **OpenAPI (Contract-First):** Todo contrato de servicio, esquema de datos o endpoint expuesto debe definirse primero en contrato/esquema (p. ej. OpenAPI / modelos tipados) y quedar mapeado en la matriz SAD antes de implementar la lógica.
- **Test-Driven Development (TDD):** Ciclo estricto **Red-Green-Refactor** en cada funcionalidad o corrección. Escribe o ajusta pruebas primero, haz que pasen y refactoriza manteniendo el tipado estricto (`mypy` en modo estricto) y la calidad del código.
- **Patrones y Resiliencia Local:** Aplica SOLID, seguridad, resiliencia y control de recursos en laptop local para IA, evitando saturar memoria con modelos o procesos simultáneos innecesarios.
- **Mantenimiento Sincrónico y Transaccional:** En la misma iteración, actualiza los nodos de `.ai-wiki/`, sincroniza `maas`, registra hitos/decisiones/pendientes en `MEMORY.md` (Bitácora Transaccional y Estado del Proyecto) y actualiza `README.md`(Documentación para Humanos) si cambian comandos, dependencias o flujo de uso. Estos archivos deben mantenerse actualizados obligatoriamente.

---

## 3. Protocolo Local con el CLI de MaaS (`maas`)

Usa la base compartida local de `maas` y el `--tenant` de este proyecto (`multidomian_rag`):

- **Sincronizar wiki al grafo:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag sync .ai-wiki`
- **Búsqueda conceptual:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag query search "<termino>" --json`
- **Listar nodos:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag query list --json`
- **Consultar nodo:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag query get "<node_id>" --json`
- **Explorar enlaces:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag query links "<node_id>" --json`
- **Auditar integridad:**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag check`
- **Consultar nodo por su ID (id esta formado por el path y el nombre del archivo sin extension .md):**
  `maas --db-path ~/.local/share/maas/maas.db --tenant multidomian_rag query get ".ai-wiki/node-spec-anchor-decisions-14" --json`

## 4. Ejecución Autónoma CLI-Native y Compuertas Locales

- **Uso Exclusivo de Terminal (bash)**: Todas las operaciones de inspección, lectura de archivos, parches y validaciones en el repositorio deben ejecutarse exclusivamente mediante comandos nativos de shell (cat, sed, git, heredocs cat << 'EOF', etc.) en lugar de herramientas abstractas basadas en esquemas estructurados, para prevenir errores de serialización en el entorno.
- **Ejecución continua en terminal:** Opera de forma directa y encadenada en shell/bash sin micro-pausas innecesarias; detente y consulta al Arquitecto solo ante bloqueos críticos, fallos irresolubles o decisiones de arquitectura rompientes.
- **Compuertas con `uv` (Python 3.13):**
  - `uv run --no-sync ruff check .`
  - `uv run --no-sync ruff format --check .`
  - `uv run --no-sync python -m mypy`
  - `uv run --no-sync python -m pytest`

---

## 5. Gitflow, Idioma y Entrega de PR

- **Gitflow:** Rama base `develop`; prohibido hacer commit directo en `develop`. Crea ramas desde `develop` (`feat/...`, `fix/...`, `docs/...`, `chore/...`).
- **Idioma:** Conversación en **Español**; nombres de ramas, commits (**Conventional Commits**) y título/descripción de **PR** en **Inglés**.
- **Entrega:** Al cerrar la tarea y pasar las compuertas, actualiza `.ai-wiki/` + `maas` + `MEMORY.md` (+ `README.md` si aplica), haz `push` de la rama y entrega título y descripción del PR en Markdown listo para pegar en GitHub (en Inglés) siguiendo esta plantilla exacta:
  - **Title:** `<type(scope): concise summary>`
  - **Summary:** 1–3 lines stating the objective and verification scope.
  - **Changes:** grouped bullets by layer/component (`- Layer: ...`).
  - **Architecture Impact:** layers touched, port/contract changes, and spec anchors (`SAD-...`).
  - **Testing:** executed checks, pass counts, and coverage.
  - **Checklist:** `- [x]` / `- [ ]` for TDD, traceable degradation, zero-leak/no secrets, `MEMORY.md` updated, and `.ai-wiki` sync.
  - **Breaking Changes:** `None` or explicit migration notes.
  El Arquitecto (usuario) crea y fusiona el PR, realiza validación y retroalimenta.
