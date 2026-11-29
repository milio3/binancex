# Tareas de Implementación: Pestaña de Entradas y Salidas

- [x] **[T001]** Crear esquemas Pydantic en `app/schemas/flujos.py` y servicio de enriquecimiento, filtrado, KPIs, exploradores blockchain y exportación en `app/services/flujos_cuenta.py`.
- [x] **[T002]** Crear router API v1 en `app/api/v1/flujos.py` (JSON, fragmento HTMX, exportación CSV/XLSX y alternar traspaso propio) y registrarlo en `app/main.py`.
- [x] **[T003]** Añadir vista web `/flujos` en `app/web/routes.py`, enlace en `app/web/templates/layouts/base.html` y plantillas Jinja2 (`pages/flujos.html`, `fragments/panel_flujos.html`, `fragments/fila_flujo.html`).
- [x] **[T004]** Crear suite de pruebas unitarias y funcionales en `tests/test_flujos.py` y actualizar versión en `app/core/config.py`.
- [x] **[T005]** Ejecutar `pytest` completo en Python 3.15 y Python 3.12, auditar UI/diff y versionar en Git con tag SemVer.
- [x] **[T006]** Añadir endpoint `POST /api/v1/flujos/{tx_id}/nota` en `app/api/v1/flujos.py` y simplificar etiquetas de red Fiat en `app/services/flujos_cuenta.py`.
- [x] **[T007]** Compactar `fila_flujo.html` y `panel_flujos.html`, refinar badges, separar columnas `Origen` y `Destino` con botones de icono, y añadir modal de nota manual + indicador visual en `pages/flujos.html`.
- [x] **[T008]** Añadir pruebas del endpoint y modal de notas en `tests/test_flujos.py`, validar en Python 3.15 y 3.12 y versionar `v0.4.1`.
