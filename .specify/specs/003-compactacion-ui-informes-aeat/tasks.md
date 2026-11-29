# Tareas: Compactación UI e Informes AEAT Individuales

- [x] **[T001]** Añadir exportación individual HTML/CSV con plantilla HTML imprimible mejorada en `app/services/exportador_informes.py` y endpoint `/api/v1/informes/descargar/individual/{informe_id}/{formato}` en `app/api/v1/informes.py`.
- [x] **[T002]** Unificar Panel Fiscal (`/`) con Extracción API, Recálculo FIFO, Subida CSV visible (auto-refresco de bóveda) y Bóveda SHA-256; eliminar botones redundantes `Actualizar` y `Estado`.
- [x] **[T003]** Mejorar Libro Maestro (`transacciones.html`, `tabla_transacciones.html`, `fila_transaccion.html`) con 25 filas por defecto, paginador inferior completo y códigos de color por grupo operativo.
- [x] **[T004]** Unificar Balance Mensual e Informe Visual en `/balance` (`pages/balance.html` + endpoint HTMX unificado) y simplificar la barra de navegación a 6 pestañas en `base.html`.
- [x] **[T005]** Actualizar `pages/informes.html` a Informes AEAT en una sola columna con descarga HTML/CSV individual y unificar botones/badges en toda la UI (`auditoria.html`, `tabla_boveda.html`, etc.).
- [x] **[T006]** Actualizar y ampliar pruebas en `tests/test_web_y_api.py` y `tests/test_exportador_y_cli.py`, ejecutar `pytest` en Python 3.15 y 3.12, y versionar en Git (`v0.5.0`).
