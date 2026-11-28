# Tareas de Implementación: BinanceX

- [x] **[T001]** Inicializar repositorio Git, entorno `uv`, `pyproject.toml`, `requirements.txt`, `.env.example`, `.gitignore` y `README.md`.
- [x] **[T002]** Implementar `app/core/config.py`, `app/core/database.py` (SQLite WAL + `PRAGMA integrity_check` + respaldo `.backup`) y `app/models/` (`DecimalExacto`, bóveda, transacciones, fiscal).
- [x] **[T003]** Crear esquemas Pydantic v2 en `app/schemas/` y tests base (`tests/conftest.py` aislado y `tests/test_health.py`).
- [ ] **[T004]** Implementar `app/services/boveda_documental.py` con almacenamiento inmutable y manifiesto `SHA-256`.
- [ ] **[T005]** Implementar `app/services/cliente_binance.py` y `app/services/sincronizador_api.py` (firma HMAC, control de peso, paginación `fromId=0` y ventanas temporales).
- [ ] **[T006]** Implementar `app/services/importador_csv.py` (lector `.tar.gz`/`.zip`/`.csv` y agrupador determinista del Libro Mayor) + tests unitarios.
- [ ] **[T007]** Implementar `app/services/reconciliador.py` (cruce API vs CSV sin duplicados y auditoría de saldos) + tests con `MockTransport`.
- [ ] **[T008]** Implementar `app/services/cotizador_eur.py` (caché local, Binance Klines EUR/USDT/BTC y fallback BCE) + tests unitarios.
- [ ] **[T009]** Implementar `app/services/motor_fiscal_fifo.py` (colas FIFO estrictas AEAT, permutas, comisiones en tercera moneda, Earn/Airdrops y lotes vivos) + tests matemáticos exhaustivos.
- [ ] **[T010]** Implementar `app/services/exportador_informes.py` (Suite de 10 informes en `.xlsx` multi-hoja, `.csv` UTF-8 e `.html` imprimible).
- [ ] **[T011]** Implementar `app/cli.py` compartiendo los servicios del backend.
- [ ] **[T012]** Implementar `app/main.py`, `app/api/health.py` y `app/api/v1/` (ingesta, transacciones, informes, auditoría).
- [ ] **[T013]** Diseñar e implementar la Web UI Dark Mate QHD 32" en `app/web/` (Jinja2 + HTMX + Alpine.js + Tailwind CSS + SVG).
- [ ] **[T014]** Añadir `Dockerfile` (`uv` + `appuser`), `compose.yml` (puerto `8050`, `TZ=Europe/Madrid`, `512M`), completar suite de tests (`pytest` en Python 3.15 y 3.12), validar Diff/Git y crear tag `v0.1.0`.
